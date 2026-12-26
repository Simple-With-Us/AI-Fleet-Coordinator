"""`platform-letter` (also `simple-chat letter`):  an Operator session letter, and the title "<LL.G.H>: <Title>", for
every interactive chat on every platform (owner request, Oct 29, 2026;  one client for all of them, Nov 11, 2026).

    platform-letter hook --platform P       the hook a platform runs: start, prompt, rename, turn and end events
    platform-letter registry OP --platform P ...   one registry API call: register, title, touch, close or show
    platform-letter show --platform P       this chat's letter from its local note; no network
    platform-letter install --platform P    add the platform's hooks (--check, --remove)
    platform-letter request [--session-id S] [--platform P]   ask the assigner for this chat's letter now, a
                                            chat with no note yet included (`request_main`)
    platform-letter gone [--platform P] [--apply]   the chats of this host that are gone for good (archived in
                                            a platform's app):  what the hooks would report, or report it now
    platform-letter repair [--platform P] [--force]   replay the start of this host's "??" chats now (what a
                                            chat's start sets off in the background, `repair_after_start`)
                                            [--backfill] drains every title without its whole identity,
                                            however old (AFC-1009)
    platform-letter parent --platform P --session-id S   the chat that started a chat, from this host's own
                                            records:  what another host's hook asks this one (read only)
    platform-letter parent-ssh-gate         the forced command of the ssh key that question arrives on

`simple-chat letter <verb>` is the same command with the same verbs.  An adapter is one file,
`simple_tools/platform_letter_<platform>.py`, with a `SPEC` (a PlatformSpec: where the platform's session id, parent
and title come from, and how a title is written) and, to be installable, an `INSTALL` (a JsonHookInstaller) or its own
`install(options, env, stdout)` for a platform whose hook configuration is not a JSON hook file.  The library does
everything else, once, for every platform:  the in-scope rule, the registry call, the note, the title, retry, touch
and close.  Claude Code and MiniMax Code are rows of the table like every other platform.

Where the letter comes from.  One assigner:  the Operator's session registry behind the Eavesdropper's registry API
(`listener_registry`, reached through `registry_api`).  Every chat on every host asks it the same way, one signed
HTTPS call per op, and nothing else:  there is no local registry file and no ssh hop (owner, Nov 11, 2026:  "one
operator that has one tool/process for all platforms").  The API's address and key come from the process
environment or, when it names neither, from Infisical through fleet_knobs (`registry_api`);  a host with neither
gets `not_configured`, which is one more way of getting no letter.  The registry keys a letter's sequence on the
seat label;  `platform` here is only the registry identity of the chat (with location, scope and session id).

No letter.  A chat that gets no letter, for any reason (the assigner refused because every pair is live, it did not
answer, the host is not configured, the location is not stated, any other error), is titled "??: <Title>" and carries
on:  nothing here ever fails a session start.  A chat that already holds a letter keeps it when a call merely fails;
only a refusal, or a registry with no registration for it, takes it off.  Later prompt, rename and turn events ask
again, at most every RETRY_SECONDS (the note's `failed_at` stamp), and the first answer that carries a letter swaps
"??" for it.  `simple-chat letter request` asks at once, whatever the stamp says, and prints the letter or the refusal
in one line.

The letters.  Every chat takes a pair (AA to ZZ).  The allocation is the assigner's own rule (`letter_space="double"`,
`letter_pick`, `parent_session_id`):  a main chat takes a doubled pair, a sub-thread the pair after its parent's
(parent CC, child CD, the next CE).  This module only asks.

What the hook does.
- A start event registers the chat, or resumes its registration, and titles it: "<LL.G.H>: <Title>" when the chat
  already has a title (or a stored one the adapter finds), else "<LL.G.H>: New Chat" until its first prompt.  A
  `compact` start only reminds the model of the letter.  The prefix is the chat's whole identity, the one its PR
  titles and post headers carry:  the pair, the generation (1 included) and the host (M Mac, S Server, C Cloud, A AWS),
  so a generation-2 server chat is "PP.2.S: Fix Login" (AFC-974).
- A prompt event titles a chat that is still on the placeholder from its first prompt, asks again for a missing
  letter (at most every ten minutes), puts the letter back on a chat whose name dropped it and sends the new words to
  the Operator, and marks the chat seen at most every half hour.  Steady-state prompts cost no call.
- A rename event does the rename part alone, for platforms that tell the hook when a title changed.
- A turn event (the end of a turn) reports what the turn touched, and asks again for a missing letter as a prompt does.
- An end event closes the registration when the chat is over for good (the spec's `close_reasons`, `None` for every
  end), which frees its letter.  Reclaiming idle letters is otherwise the assigner's own sweep:  no client sweeps.

The letter stays on the title (owner ruling AFC-1018, December 17, 2026:  "we don't need ever strip now that we have
generation number in there").  When the assigner closes a chat's row the note holds no letter any more (the state
`closed`, with its history `labels` and `gone_at`), so the pair is free for the next chat, and the title keeps the
identity the chat last showed:  the generation in the prefix is never issued twice, so a chat that takes the letter
later never shows the same identity.  A retired chat whose title does lose its letter gets it back from its own note
(`retired_prefix`, `_restore_retired`), with no registry call.

An idle chat is not gone (the same ruling, December 17, 2026:  "idle chat should just keep its existing
letter pair and generation for all platforms").  A chat keeps the letter and the generation its title shows,
however long its hook has been quiet, and nothing here reports it gone or retires its note merely for being
quiet.  Only the platform's own word that a chat is archived or deleted names it gone (`gone_sessions`,
`gone_elsewhere`), and the letter reconcile (`reconcile_letters`) settles a note only on the assigner's positive
word about that chat's own pair and generation:  an answer that names no one chat, a pair being live under
several chats at once (concurrent generations, AFC-925), leaves the note and the title exactly as they are.

Chats that are gone for good.  A platform's app can end a chat with no hook event of its own (a desktop app that
archives one), so its letter would stay taken until the assigner's idle sweep.  An adapter that can tell names
those chats, and a chat's start reports them:  one `report-gone` call to the assigner for the platform and a
location, at most once per GONE_REPORT_SECONDS (a stamp beside the notes).  A chat's start also sets off the
replay of the start of this host's chats still showing "??: " (an app-driven chat's hook never runs, so a letter
lost between the assigner and the note would otherwise stay lost), at most once per REPAIR_SWEEP_SECONDS:  one
detached `platform-letter repair` run for the platform and location, so the chat's own start never waits for it
(`repair_after_start`, `repair_unlettered`).  A platform's row says where its "??" chats come from
(`unlettered_sessions`) or why it has none (`unlettered_feed`).
`gone_sessions` answers for this
host's own chats that hold a letter and names the ones the platform has archived:  an archived chat is gone for good
however long ago its hook last ran, so its letter is not held for an hour after the archive.  `gone_elsewhere` answers for
chats the platform's app on this host runs at another location, whose notes this host does not hold;  they go in
a report of their own for that location.  The assigner closes the open rows named, and refuses a report that
would close more than its share of a location's live rows.  Nothing schedules it, and nothing it does can fail a
chat's start (`report_gone`, `report_gone_elsewhere`).  `gone` shows what would be reported, and `gone --apply`
reports it now.

No host sweeps (AGENTS.md "One Operator, No Special Seats";  the decision is written down in
docs/protocols/operator-role.md, "Letters:  What A Host May Do").  The one stale sweep is the Eavesdropper's
(`listener_registry.Sweeper`), on its own timer, for every platform.  A host only REPORTS what it knows (the gone
report) and REQUESTS letters (a start, a prompt, `request`, the repair):  both ride on its chats' own hook events,
and no host runs a timer, a LaunchAgent or a unit for letters.

A parent on another host.  A platform's app can keep its record of which chat started which on one host (the
Mac) while the chat's hook runs on another.  SESSION_LETTER_MAC_SSH (the hook's `--mac-ssh` flag, which `install
--mac-ssh DEST` writes) names the ssh destination of the Mac for an adapter that can ask it (`mac_ssh`), and
`parent` is the read-only verb such an adapter runs there:  it prints the parent's session id, or nothing.  The
key it arrives on is installed on the Mac with a forced command, `parent-ssh-gate`, so it can run nothing else:
the gate compares the whole command with the one shape `parent_ssh_command` builds and never hands it to a
shell.  A chat's parent is asked for once:  the note keeps one that was found, and a lookup that found none is not
repeated for RETRY_SECONDS (`parent_of`).

The title reaches the chat the way the platform allows: in the hook's own output (`hook` style, a `sessionTitle`
field), through the adapter's `title_writer` (a callable that renames the chat natively), or from a plugin that reads
the `json` output.  A writer that fails leaves the title pending and is tried again on the next prompt.  A platform
with neither route is told its letter and asked to keep it in a name the owner gives.  A platform that takes the
hook's title for some chats only says so through its adapter's `title_advice`:  the line it answers goes to the
chat's own model with the start or prompt context, once per RETRY_SECONDS while it stays the same (`advice`).

The hook never blocks a chat: every failure is a line of context, or nothing, and exit 0.  Only interactive chats
take part: a launcher-run session never does (`identity.launched`, unless the spec names that launcher), nor a
headless or exec run, nor a sub-agent run unless the platform records the chat that started it.  SESSION_LETTER=0
turns it off, the same switch on every platform.  The location is the fleet location, never a guess: darwin is the
Mac, and any other host must state its location (`server` or `aws`).  A chat on a host that does not
say is a "??" chat until it does.  Titles go through the fleet's secret scanner before they are stored or relayed.

Python 3.11+, standard library only.
"""

from __future__ import annotations

import copy
import io
import json
import math
import os
import pkgutil
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, TextIO

from . import identity as I
from . import live as L
from . import secretscan
from . import session_ids as SI

ENTRY = "platform-letter"
SCOPE = "default"
# Only adapters explicitly enabled on the intermittent host register there.
DEFAULT_LOCATIONS = ("mac", "server")
LOCATIONS = DEFAULT_LOCATIONS + ("aws",)
HOST_CODES = I.HOST_CODES
REGISTRY_LOCATIONS = tuple(HOST_CODES)
PLATFORM_RE = re.compile(r"[a-z][a-z0-9-]{1,31}")
LABEL_RE = re.compile(r"[A-Z]{1,2}")

ENV_OFF = "SESSION_LETTER"
ENV_LOCATION = "SESSION_LETTER_LOCATION"
ENV_CLOSE_ON = "SESSION_LETTER_CLOSE_ON"
#: The ssh destination of the Mac, for a hook on another host whose adapter must ask the Mac something only it
#: holds (`mac_ssh`).  The hook's `--mac-ssh DEST` flag sets it, since a hook file has no env block.
ENV_MAC_SSH = "SESSION_LETTER_MAC_SSH"
#: Set to "0" to stop the hook from bringing the host's hook file current (the reconcile is on by default).
ENV_RECONCILE = "SESSION_LETTER_RECONCILE"
#: What an ssh destination may look like:  a host or user@host, and nothing ssh could read as an option.
MAC_SSH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,252}")

TOUCH_SECONDS = 1800
# The stamp that throttles asking again:  a chat whose ask failed (no letter, or a send the registry did not take)
# asks again no sooner than this after `failed_at` (or `sync_failed_at`).  `simple-chat letter request` ignores it.
RETRY_SECONDS = 600
# The gone report (`report_gone`, `report_gone_elsewhere`):  a host reports the gone chats of a platform and
# location at most this often, reads at most GONE_SCAN_ALL of the newest notes to find them, names at most
# GONE_REPORT_IDS in one call (the assigner's own limit, listener_registry.MAX_GONE_IDS), and remembers at most
# GONE_SENT_IDS chats of another location that it has reported.  A chat's quiet time never names it:  the report
# asks only what the platform says is archived or deleted (AFC-1018).  GONE_QUIET_SECONDS and GONE_SCAN_NOTES
# bound the quiet scan (`quiet_chats`), which no report makes;  the reconcile pass is what offers a chat that has
# been idle that long (`reconcile_letters`).
GONE_REPORT_SECONDS = 3600
GONE_QUIET_SECONDS = 3600
GONE_SCAN_NOTES = 2000
#: The archive path reads every note of the host, not only the newest ones:  a chat that has waited longest must
#: still reach the adapter, or its letter is never freed.  The report, not this scan, bounds what is sent.
GONE_SCAN_ALL = 20000
GONE_REPORT_IDS = 500
#: The most bytes of the `--gone` JSON that are parsed (500 ids of a session id's length are about 40 KB).
GONE_JSON_BYTES = 256 * 1024
GONE_SENT_IDS = 2000
# The unlettered repair (`repair_unlettered`):  it replays the start of this host's
# chats that still show the "??: " placeholder, at most this often (a stamp beside the notes).  An app-driven
# chat's hook never runs, so a letter whose hook run died after the register - or an ask that never reached the
# assigner - would otherwise keep a chat "??: " until its next CLI or Desktop event;  the pass is the way back
# for those chats.  The pass never runs inside a chat's own start:  one replay can chain a register's three API
# calls, its parents' ensures and a rename past any hook's budget, so a chat's start only sets off a detached
# `platform-letter repair` run when the stamp says a pass is due (`repair_after_start`), and that run pays for
# it.  No host runs a timer for it (the one-Operator rule:  only the Eavesdropper sweeps).
REPAIR_SWEEP_SECONDS = 3600
# The most wall-clock time one repair pass spends STARTING replays, so a detached run stays quick.  One replay
# in flight can outlast this gate - a register call is up to _API_TIMEOUT seconds, a parent's ensure a second
# one, a rename up to the adapter's RPC_SECONDS - so the gate leaves room for that one replay instead of
# pretending to bound the whole pass.  A candidate the budget cuts waits for the next pass.
REPAIR_PASS_SECONDS = 5
#: The most chats one pass replays:  the repair is real work on a live chat's start budget.
REPAIR_MAX_CHATS = 5
#: How long a claim beside the repair stamp holds:  the lock a pass takes to read and write the stamp as one step
#: (`_claim`), and the spawn claim a chat's start takes before it sets off a run, so several chats starting in the
#: same moment set off one run between them.  A claim older than this is a holder that died, and is taken over.
REPAIR_LOCK_SECONDS = 30
REPAIR_SPAWN_CLAIM_SECONDS = 300
#: The reconcile pass asks the assigner about this host's lettered chats,  so it has a window of its own.
RECONCILE_SWEEP_SECONDS = 3600
#: How many chats one reconcile pass asks about.  The quietest go first,  so a backlog of stale titles is drained
#: from the oldest end and a host with many chats never spends a pass on all of them at once.
RECONCILE_MAX_CHATS = 50
# The enrollment of a lettered chat's own sub-thread children (`enroll_children`), on the turn-end event of the
# chat that started them:  a platform that runs no hook inside a sub-agent (ZCode) would otherwise leave every
# child unlettered, so the parent - whose turn end already runs - enrolls its own.  At most CHILD_ENROLL_MAX
# children are replayed per pass, and a pass starts no new replay once CHILD_ENROLL_SECONDS have gone by (the
# repair pass's own shape:  one replay in flight may outlast the gate, and the rest wait for the next pass).  A
# child the assigner refused a letter (its parent's row is full) holds a failed note, so RETRY_SECONDS holds its
# next try back;  the ephemeral letters sub-agents consume are freed by the assigner's own stale sweep, like
# every quiet chat's.
CHILD_ENROLL_MAX = 8
CHILD_ENROLL_SECONDS = 5
#: What a chat with no letter carries where the letter goes ("??: Fix Login"), owner Nov 11, 2026:  "just make threads
#: label themselves ??: Title whenever no letters are received".
UNLETTERED = "??"
# How many generations of parents (a sub-thread's parent, that parent's parent, and so on) are registered ahead of a
# sub-thread, a bound against a store that names a loop.
PARENT_DEPTH = 3
PLACEHOLDER = "New Chat"
TITLE_WORDS = 7
TITLE_CHARS = 60
# The most prompt text a title is looked for in, and the most words scanned for secrets: a pasted wall of text
# costs a bounded amount of work inside the hook's budget.
PROMPT_SCAN_CHARS = 4096
PROMPT_SCAN_WORDS = 64
# The scanner's context rules ("api_key: <value>", "authorization: bearer <value>", "Linear client secret = <value>")
# span several words, so a prompt word is scanned together with the words kept before it, this many at most.
SECRET_WINDOW = 12
# Generated titles never need pasted keys, hashes or armored data.  These guards are local to prompt extraction;
# they do not change the shared scanner's policy for source code or other fleet text.
PROMPT_OPAQUE_RUN = re.compile(r"[A-Za-z0-9_+/=.-]{28,}")
PROMPT_ARMOR = re.compile(
    r"-----BEGIN (?P<kind>[A-Z0-9 ]+)-----.*?(?:-----END (?P=kind)-----|\Z)",
    re.DOTALL | re.IGNORECASE,
)
PROMPT_QUOTES = str.maketrans("", "", "\"'`\\*“”‘’")
PROMPT_CREDENTIAL_WORDS = frozenset(
    {"api", "key", "password", "token", "secret", "bearer", "authorization"}
)
STDIN_LIMIT = 1 << 20
# What the registry side answers for a chat it has no registration for (the registry was restored from an older copy,
# or never saw the chat), and what the hook reads as "register again".
NO_REGISTRATION = "this chat has no registration"
# Why a chat on a host that did not state its fleet location gets no letter (it is a "??" chat until it does).
NO_LOCATION = (
    "this host's fleet location is not stated (--location or %s)" % "SESSION_LETTER_LOCATION"
)

#: The events the library knows, whatever a platform calls them.  `turn` is the end of one turn (Claude Code's and
#: ZCode's Stop):  it reports what the turn touched (AFC-702) and never closes anything.  `tool` is a call about to
#: run inside a turn (Muse Code's PreToolUse):  it hands parked wakes over and nothing else, so a held chat wakes
#: in a turn no typed prompt started (AFC-1024).  A spec maps its own event to each;  none does by default.
EVENTS = ("start", "prompt", "rename", "end", "turn", "tool")
#: The event names Claude Code and Codex style hooks use, and the default for a spec.
DEFAULT_EVENTS = {"SessionStart": "start", "UserPromptSubmit": "prompt", "SessionEnd": "end"}
#: Timeouts in seconds for those hook entries.  A register chains at most three registry API calls (register, reopen,
#: update) of _API_TIMEOUT each, and a SessionEnd budget is often 1.5 seconds, too short for that, so every entry
#: names its own.
HOOK_TIMEOUTS = {"SessionStart": 20, "UserPromptSubmit": 15, "SessionEnd": 15, "PreToolUse": 15}
#: The most parked-wake text one hook call hands over, in characters (AFC-1136).  Muse Code 1.5.5 cuts some
#: hook text at 10,000 characters, and a wake cut off after it was consumed would be lost, so what does not
#: fit stays parked for the next call.
PARKED_CONTEXT_MAX = 8000
#: The `source` values of a start event after which a hook-output title is applied.
TITLE_SOURCES = ("startup", "resume", "fork")
#: The `source` values of a start event for a chat made from another chat: its title is the other chat's, letter and
#: all, so the other chat's letter is not this chat's and comes off.
CARRIED_SOURCES = ("fork", "branch", "copy")
#: What a chat is, for the in-scope rule.
KINDS = ("chat", "headless", "subagent")
#: The payload keys that only an event from inside a sub-agent carries.  Muse Code (read from 1.5.5) sends a
#: sub-agent's tool call with the CHAT's own `session_id` and names the sub-agent in `agent_id`, and Claude Code's
#: hook reference documents `agent_id` for the same, so the session id alone cannot tell the two apart (AFC-1134).
#: `subagent_id` is Muse's name for it on SubagentStart and SubagentStop.  `agent_type` is not one of these:  a
#: main chat that was started with an agent of its own carries it too.
SUBAGENT_KEYS = ("agent_id", "subagent_id")
OUTPUT_STYLES = ("hook", "text", "json")
_HOOK_NAMES = {"start": "SessionStart", "prompt": "UserPromptSubmit", "rename": "SessionRename"}

#: A letter at the head of a title, in every form a title has carried:  "AA: " (generation one, before AFC-974),
#: "AA.4: " (a later generation, before AFC-974) and "AA.4.S: " (the whole identity, every title since).
LETTER_FORM = rf"(?:\.[1-9][0-9]*(?:\.{I.HOST_PATTERN})?)?"
LETTER_PREFIX = re.compile(r"^[A-Z]{1,2}%s: " % LETTER_FORM)
#: The no-letter mark at the head of a title, as many times as a platform stacked it.
UNLETTERED_PREFIX = re.compile(r"^(?:\?\?: ?)+")
# A word starts with a letter or digit of any script (accents, Cyrillic, CJK) and goes on with letters, digits and the
# marks a name can carry ( ' ’ + # . - ), so "configuración" and "请修复登录页面" are words and an underscore is a break.
WORD = re.compile(r"[^\W_](?:[^\W_]|['’+#.\-])*")
SMALL_WORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "as",
        "at",
        "but",
        "by",
        "for",
        "from",
        "in",
        "into",
        "nor",
        "of",
        "on",
        "or",
        "per",
        "the",
        "to",
        "via",
        "vs",
        "with",
    ]
)

Runner = Callable[..., Any]
Accessor = Callable[[Mapping[str, Any], Mapping[str, str]], str]


# --------------------------------------------------------------------------------------------
# What differs per platform
# --------------------------------------------------------------------------------------------


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def one_line(text: object) -> str:
    return " ".join(str(text or "").split())


def tidy(text: object) -> str:
    """`one_line` without control characters or lone surrogates (a title cut mid-emoji at a UTF-16 boundary): neither
    survives an ssh command line, and a NUL is not a character a title can hold."""
    return one_line(
        "".join(ch for ch in one_line(text) if unicodedata.category(ch) not in ("Cc", "Cs"))
    )


def from_payload(*keys: str) -> Accessor:
    """An accessor that reads the first of `keys` holding a string in the hook payload (or plugin event)."""

    def read(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
        for key in keys:
            value = _text(payload.get(key))
            if value:
                return value
        return ""

    return read


def from_env(*names: str) -> Accessor:
    """An accessor that reads the first of the environment variables `names` that is set."""

    def read(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
        for name in names:
            value = _text(env.get(name))
            if value:
                return value
        return ""

    return read


def either(*readers: Accessor) -> Accessor:
    """An accessor that tries each reader in turn, and answers with the first non-empty value."""

    def read(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
        for reader in readers:
            value = reader(payload, env)
            if value:
                return value
        return ""

    return read


def no_parent(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
    return ""


def always_chat(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
    return "chat"


def no_stored_title(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
    return ""


def payload_title(payload: Mapping[str, Any], env: Mapping[str, str] | None = None) -> str:
    """The chat's title as the platform shows it now, when the hook payload carries one."""
    return one_line(payload.get("session_title") or payload.get("title"))


# Registry credentials belong to the letter client, never a platform's title or inspection process.
_OPERATOR_CHILD_SECRETS = frozenset(
    {
        "SIMPLE_TOOLS_OPERATOR_REGISTRY_INFISICAL_TOKEN",
        "FLEET_KNOBS_INFISICAL_TOKEN",
        "FLEET_KNOBS_WRITE_TOKEN",
        "SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY",
        "INFISICAL_TOKEN",
        "INFISICAL_AI_FLEET_COORDINATOR_TOKEN",
        "FLEET_RECALL_INFISICAL_TOKEN",
    }
)


def child_process_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Keep the platform's launcher environment while removing the Operator's private credentials.

    The parent mapping stays intact for registry calls.  All adapters share this boundary, including
    direct RPC callers that do not enter through a TitleRequest."""
    source = os.environ if env is None else env
    return {name: value for name, value in source.items() if name not in _OPERATOR_CHILD_SECRETS}


@dataclass(frozen=True)
class TitleRequest:
    """One title for an adapter's `title_writer` to put on the chat natively.  `title` is the whole "XX: Words",
    `words` the part after the letter, `current` what the platform shows now (may be empty), and `reason` one of
    start, prompt, rename, retry, reissue or repair.  `shown` is the title the hook itself last put on the chat ("" when
    none) and `held` the letters the chat holds or held, so a writer that guards a person's name can tell the hook's
    own earlier title ("??: Words", "CC: Words") from a name a person gave.  The writer returns True when the chat
    now carries the title."""

    platform: str
    session_id: str
    label: str
    title: str
    words: str
    current: str
    reason: str
    data: Mapping[str, Any]
    env: Mapping[str, str]
    shown: str = ""
    held: tuple[str, ...] = ()
    #: The whole prefix `title` carries ("PP.2.S: ", or "??: "), so an adapter that wraps a person's words or tells
    #: the model a title never rebuilds it from the bare letter (AFC-974).
    prefix: str = ""
    # Parent-only registry capability; no credential mapping is part of the request.
    record_thread_link: Callable[[str], dict[str, Any]] | None = field(
        default=None, repr=False, compare=False
    )
    #: What the chat's note last saw its writer leave on the chat (AFC-922):  True a name the writer keeps in place
    #: of the title, False the hook's own title, None until either happened in that note's life.  A platform whose
    #: chat list lags behind its store has its model rename only while the store holds the hook's title.
    kept: bool | None = None
    #: How the writer, or an adapter's one read of the store, says what the chat carries (True a kept name), so the
    #: note keeps it for later events.
    record_kept: Callable[[bool], None] | None = field(default=None, repr=False, compare=False)


TitleWriter = Callable[[TitleRequest], bool]


def note_kept(note: Mapping[str, Any]) -> bool | None:
    """What the chat's note last saw its writer leave on the chat (`kept`):  True or False, None when it never did."""
    kept = note.get("kept")
    return kept if isinstance(kept, bool) else None


def _record_kept(note: dict[str, Any]) -> Callable[[bool], None]:
    """How an adapter's advice records what it found the chat carries, the way a writer records a name it keeps."""

    def record(kept: bool) -> None:
        note["kept"] = bool(kept)

    return record


#: An adapter's `title_advice`:  from the title the hook wants on the chat (a TitleRequest, `reason` start or
#: prompt), the line to give the chat's own model when the platform will not take that title from the hook, or "".
TitleAdvice = Callable[[TitleRequest], str]
#: An adapter's `gone_sessions`:  from the environment and the session ids of this host's lettered chats, the ids of
#: the ones that are gone for good (its app archived or deleted them).  Ids only, and any doubt leaves a chat out.
#: A chat is never gone for being idle (owner ruling AFC-1018, December 17, 2026):  a platform that cannot say
#: which of its chats are archived names none, and every idle chat keeps its letter.
GoneSessions = Callable[[Mapping[str, str], frozenset[str]], Iterable[str] | None]
#: An adapter's `gone_elsewhere`:  from the environment and a location other than this host's, the session ids
#: of chats that run there and are gone for good, as this host's own records of them say (a platform's app on
#: one host can run chats on another).  Ids only, bounded by the adapter, and any doubt leaves a chat out.
GoneElsewhere = Callable[[Mapping[str, str], str], Iterable[str] | None]
#: An adapter's `unlettered_sessions`:  from the environment, the session ids of this host's chats that still
#: carry the "??: " placeholder title, newest first.  Ids only, bounded by the adapter, and any doubt leaves a
#: chat out.
UnletteredSessions = Callable[[Mapping[str, str]], Iterable[str] | None]
#: An adapter's `child_sessions`:  from the environment and the session id of a chat that holds a letter, the
#: ids of this host's sub-thread children of that chat that may still need one, newest first.  Ids only,
#: bounded by the adapter, and any doubt answers none.
ChildSessions = Callable[[Mapping[str, str], str], Iterable[str] | None]
#: An adapter's `live_chats`:  from the environment, the chats this host still holds open and the host's own
#: last-activity time for each, as native session id to an ISO 8601 instant.  The host knows better than the
#: sweep whether a chat is still open,  so this is what the liveness report carries (AFC-878).  Any doubt
#: leaves a chat out,  and a host that cannot answer reports nothing at all.
LiveChats = Callable[[Mapping[str, str]], Mapping[str, str] | None]


@dataclass(frozen=True)
class PlatformSpec:
    """Everything that differs per platform.  The accessors take (payload, env): the hook payload, or the plugin's
    event as a dict, and the process environment.

    platform / seat / source   the registry namespace, the seat tag (or an accessor that reads it, for a launcher
                               whose bots each have a seat) and the source name of its registrations
    display                    how context lines name the platform (the address is "@**Codex** CC")
    session_id / parent_id     the native session id and, for a sub-thread, its parent chat's native id
    kind                       "chat", "headless" (an exec or ephemeral run) or "subagent": the in-scope rule
    current_title              the title as the platform shows it now, "" when it does not say
    stored_title               the title of an existing chat from the platform's own store, "" when unknown
    events                     the platform's event names, mapped to start, prompt, rename and end
    close_reasons              the end reasons that close a registration; None closes on every end event
    session_env                the environment variables that hold the chat's session id inside the chat's own
                               shell, for `request` run with no --session-id (AGENT_SESSION is read for every spec)
    title_writer / title_in_output   how a title reaches the chat (see the module docstring)
    output                     "hook" (Claude style hookSpecificOutput), "text" (plain stdout) or "json"
    launchers                  the launchers whose sessions DO take a letter under this spec (BotFleet's own spec
                               names "botfleet"); a session any other launcher started never does
    title_sources              the start sources after which a hook-output title is applied
    locations                  the fleet locations the platform runs on (Grok and Antigravity: only "mac"); a hook
                               on any other takes no letter
    call_timeout               for a platform whose runtime stops its hook sooner than the shared budget
                               allows:  how long one registry call from that platform's hook may take, in
                               seconds (0 for the shared one), so the row's chain of calls fits inside its
                               own hook's timeout
    parent_call_timeout        the deadline for one ancestor's best-effort registration (0 for the row's
                               own):  an ancestor that cannot be registered does not stop the chat's own
                               registration, so it must not eat the chat's budget
    hook_budget               how many seconds this platform's hook has before its runtime stops it:
                               the row's own budget (0 for the shared one), which is what the ancestor
                               walk may spend, the chat's own chain being reserved out of it.  An adapter
                               wires it from the timeouts its installer writes (`tightest_budget`), and
                               the per-call timeout is derived from it (`registry_call_timeout`, AFC-816)
    quiet_events               platform events whose hook output the platform does not take (Codex's SubagentStop has
                               no hookSpecificOutput): the hook still runs, and prints nothing for them
    chat_payload               from a native session id, the payload that chat's own start event would carry; it lets
                               the library look up a chat the hook did not fire for.  A sub-thread registers after its
                               parent, so a spec that has it registers a parent that holds no live registration first
    title_advice               for a platform that takes the hook's title for some chats only:  from the title the
                               hook wants on the chat, the line that has the chat's own model set it, or "" (`advice`)
    gone_sessions              for a platform whose app ends chats with no hook event (an archive):  which of the
                               session ids asked about are gone for good, for the hooks' gone report (`report_gone`)
    gone_elsewhere             for a platform whose app on this host runs chats at another location:  the session
                               ids of the ones there that are gone for good (`report_gone_elsewhere`).  Neither
                               is ever asked about a chat for being idle:  an idle chat is not gone (AFC-1018)
    unlettered_sessions        for a platform whose own session store on this host lists its chats with the titles
                               the hook put on them:  the ids of the ones whose title carries no letter, for the
                               repair a chat's start sets off (`repair_after_start`, `repair_unlettered`)
    backfill_sessions          for a platform with `unlettered_sessions`:  the same listing without the repair
                               window, for `repair --backfill` — the drain of every chat whose title still lacks
                               its whole identity, however old (chats from before the hooks were installed,
                               owner ruling AFC-1009, December 16, 2026).  Absent:  the platform has no drain.
    child_sessions             for a platform that runs no hook inside a sub-agent (ZCode):  the ids of this host's
                               sub-thread children of a lettered chat, for the enrollment the chat's own turn end
                               makes (`enroll_children`)
    unlettered_feed            for a row with no `unlettered_sessions`:  why it has none, in one line (the platform is
                               hook-only:  no store this host can list, or titles that never carry "??: ").  Every
                               row of the table says one or the other (test_platform_letter_feeds)
    retired_note               for a platform whose retired client kept a chat's letter somewhere of its own:
                               from the environment and a session id, what it held (label, location, title,
                               seen), so a chat that is open across the change keeps its letter (`adopted_note`)
    retired_env                for a platform whose retired client read its settings from the environment:  the
                               names it read, by what they mean here ("off", "--location", "--mac-ssh"), so a
                               hook entry of that client that is still installed means what it meant
                               (`retired_argv`)
    retired_files              the files that retired client left on a host, under the home folder:  wrappers
                               nothing runs any more, which `install --check` names while they are there
    """

    platform: str
    seat: str | Accessor
    source: str
    display: str
    session_id: Accessor = field(default=from_payload("session_id"))
    parent_id: Accessor = field(default=no_parent)
    kind: Accessor = field(default=always_chat)
    current_title: Callable[..., str] = field(default=payload_title)
    stored_title: Accessor = field(default=no_stored_title)
    events: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_EVENTS))
    close_reasons: tuple[str, ...] | None = None
    title_writer: TitleWriter | None = None
    title_in_output: bool = False
    output: str = "hook"
    launchers: tuple[str, ...] = ()
    title_sources: tuple[str, ...] = TITLE_SOURCES
    locations: tuple[str, ...] = DEFAULT_LOCATIONS
    call_timeout: int = 0
    parent_call_timeout: int = 0
    hook_budget: int = 0
    quiet_events: tuple[str, ...] = ()
    chat_payload: Callable[[str], Mapping[str, Any]] | None = None
    session_env: tuple[str, ...] = ()
    title_advice: TitleAdvice | None = None
    gone_sessions: GoneSessions | None = None
    gone_elsewhere: GoneElsewhere | None = None
    unlettered_sessions: UnletteredSessions | None = None
    backfill_sessions: UnletteredSessions | None = None
    child_sessions: ChildSessions | None = None
    unlettered_feed: str = ""
    live_chats: LiveChats | None = None
    retired_note: Callable[[Mapping[str, str], str], Mapping[str, Any] | None] | None = None
    retired_env: Mapping[str, str] = field(default_factory=dict)
    retired_files: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not PLATFORM_RE.fullmatch(self.platform):
            raise ValueError("%r is not a platform name" % self.platform)
        if isinstance(self.seat, str):
            if not I.valid_seat(self.seat) or I.canonical_seat(self.seat) != self.seat:
                raise ValueError("%r is not a canonical seat tag" % self.seat)
        elif not callable(self.seat):
            raise ValueError("a seat is a tag or an accessor")
        if not self.source.strip() or not self.display.strip():
            raise ValueError("a spec needs a source and a display name")
        if self.output not in OUTPUT_STYLES:
            raise ValueError("output must be one of %s" % ", ".join(OUTPUT_STYLES))
        if any(v not in EVENTS for v in self.events.values()):
            raise ValueError("events must map to %s" % ", ".join(EVENTS))
        if not self.locations or any(v not in LOCATIONS for v in self.locations):
            raise ValueError("locations must be some of %s" % ", ".join(LOCATIONS))

    @property
    def gone_locations(self) -> tuple[str, ...]:
        """Only hosts with archive evidence can participate in desktop gone reports."""
        return tuple(where for where in self.locations if where in DEFAULT_LOCATIONS)

    @property
    def titles(self) -> bool:
        """The hook can put a title on the chat:  through a writer, or in its own output."""
        return self.title_writer is not None or self.title_in_output or self.output == "json"

    def seat_for(self, payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
        """The canonical seat tag this chat registers under, or "" when there is none.  Most platforms are one seat;
        a launcher's spec (BotFleet) reads the bot's seat from the environment (`from_env("AGENT_LAUNCH_SEAT")`)."""
        raw = self.seat if isinstance(self.seat, str) else self.seat(payload, env)
        seat = I.canonical_seat(raw)
        return seat if I.valid_seat(seat) else ""


#: Adapters that registered themselves in process (a test, or a platform with no module of its own).
SPECS: dict[str, PlatformSpec] = {}


def register_spec(spec: PlatformSpec) -> PlatformSpec:
    SPECS[spec.platform] = spec
    return spec


def load_adapter(platform: str) -> Any:
    """The adapter module `simple_tools/platform_letter_<platform>.py`, or None.  The name is checked first, so an
    argument can never name any other module."""
    if not PLATFORM_RE.fullmatch(platform or ""):
        return None
    import importlib

    name = "%s.platform_letter_%s" % (__package__ or "simple_tools", platform.replace("-", "_"))
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def load_spec(platform: str) -> PlatformSpec | None:
    """The spec for `platform`: one registered in process, else its adapter module's SPEC."""
    if platform in SPECS:
        return SPECS[platform]
    module = load_adapter(platform)
    spec = getattr(module, "SPEC", None)
    return spec if isinstance(spec, PlatformSpec) and spec.platform == platform else None


# --------------------------------------------------------------------------------------------
# Whether, and where
# --------------------------------------------------------------------------------------------


def in_scope(spec: PlatformSpec, env: Mapping[str, str], data: Mapping[str, Any]) -> bool:
    """Only interactive chats take a letter.  A session a launcher started never does (BotFleet, Grok Bot and the
    wake runs have their own handles), unless the spec names that launcher; a headless run never does; a sub-agent
    run does only when the platform records the chat that started it (it is then a sub-thread).  SESSION_LETTER=0
    turns the hook off, on every platform."""
    if _text(env.get(ENV_OFF)) == "0":
        return False
    if I.launched(env) and I.launcher_of(env) not in spec.launchers:
        return False
    kind = _text(spec.kind(data, env))
    if kind == "chat":
        return True
    return kind == "subagent" and bool(spec.parent_id(data, env))


def location(env: Mapping[str, str], platform: str = sys.platform, flag: str = "") -> str | None:
    """The fleet location of this chat, or None when it cannot be stated: darwin is the Mac, and any other host
    must say so, with --location or SESSION_LETTER_LOCATION.  A value that is not a fleet location is refused rather
    than passed on."""
    forced = (_text(flag) or _text(env.get(ENV_LOCATION))).lower()
    if forced:
        return forced if forced in LOCATIONS else None
    return "mac" if platform == "darwin" else None


def mac_ssh(env: Mapping[str, str]) -> str:
    """The ssh destination of the Mac this host was told (SESSION_LETTER_MAC_SSH, or the hook's `--mac-ssh`), or
    "" when it names none or names something that is not a destination.  For an adapter whose platform keeps what
    it needs on the Mac while the chat's hook runs on another host:  the destination is configuration, never a
    constant, and nothing in this library connects anywhere by itself."""
    dest = _text(env.get(ENV_MAC_SSH))
    return dest if MAC_SSH_RE.fullmatch(dest) else ""


def profile_home(env: Mapping[str, str]) -> str:
    """The native hook configuration directory, even when a Windows shell overrides HOME."""
    if sys.platform == "win32":
        profile = _text(env.get("USERPROFILE"))
        if os.path.isabs(profile):
            return profile
    return str(env.get("HOME") or os.path.expanduser("~"))


def note_path(env: Mapping[str, str], who: str, sid: str) -> str:
    """Where a chat's note lives: under the state root, in a folder named by a plain seat token only, so a seat
    value with a separator can never place the note anywhere else."""
    safe = I.valid_seat(who) or "UNKNOWN"
    return os.path.join(L.state_root(env), safe, "letters", sid + ".json")


def lettered_ids(env: Mapping[str, str], who: str, platform: str, where: str) -> set[str] | None:
    """The session ids of this host's chats that hold a letter, from the host's own notes.

    The live-chat report names the chats the host still holds open, and the sweep can only act on
    a chat that holds a letter:  a chat with no letter has nothing to recycle.  So the report carries
    the lettered chats only, and a host with a thousand open chats sends a report of a few dozen
    (AFC-923:  the full report was refused as too large, and the host could never say what it still
    held).

    None when the notes cannot be read at all:  a host that cannot say which of its chats hold a
    letter cannot say which of them it still holds open either,  and a report of nothing would tell
    the registry that every one of them ended (AFC-878)."""
    folder = os.path.dirname(note_path(env, who, "stamp"))
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return None
    held: set[str] = set()
    for name in names:
        if not name.endswith(".json") or name.startswith("."):
            continue
        note = _read_json(os.path.join(folder, name))
        if not isinstance(note, dict):
            continue
        if note.get("platform") != platform or note.get("location") != where:
            continue
        if not lettered(note):
            continue
        sid = str(note.get("session_id") or name[: -len(".json")]).strip()
        if sid:
            held.add(sid)
    return held


def note_holds_letter(env: Mapping[str, str], who: str, sid: str) -> bool:
    """True when the chat's own note on this host says it holds a letter (open, with a label):  the hook's
    record of what the assigner issued it, read with no call.  A chat with no note, one that was refused or
    failed, one held by another seat, or a note that cannot be read answers False.  An adapter's listing asks
    this about a chat the hook did not run for (a sub-agent child's parent, on a platform that runs no hook
    inside a sub-agent), so the pass it feeds registers the child, never a parent nobody ever lettered."""
    try:
        return lettered(_read_json(note_path(env, who, sid)))
    except Exception:  # noqa: BLE001 - a note that cannot be read is one that holds no letter
        return False


# --------------------------------------------------------------------------------------------
# Titles
# --------------------------------------------------------------------------------------------


def english_words(text: object) -> bool:
    """True when every letter in the text is a Latin one, so the text can carry a chat's topic.

    Every title this fleet writes is English (owner, Nov 18, 2026:  a Chinese title in the app is the same
    violation as a Chinese chat name).  The check reads the Unicode name of every letter, so a title that
    mixes Latin words with another script is refused as well, and a title with no letters at all passes."""
    for ch in str(text or ""):
        if not ch.isalpha():
            continue
        try:
            name = unicodedata.name(ch)
        except ValueError:
            return False
        if not name.startswith("LATIN"):
            return False
    return True


def lettered_topic(words: object) -> str:
    """The words a chat that holds a letter carries under it:  them when they are English, and "" when they are not.

    A chat with no letter keeps its own name in whatever script its owner wrote it in (the client is
    script-neutral there), but the words under a letter are the ones the whole fleet reads, and every title
    this fleet writes is English (owner, Nov 18, 2026:  a Chinese title in the app is the same violation as
    a Chinese chat name, and a title with no letter prefix is invisible to the owner's scan)."""
    text = one_line(words)
    return text if english_words(text) else ""


def chat_name(text: object) -> str:
    """The name a chat carries, as the fleet may keep it:  one line, nothing in it that looks like a credential, and
    no control character or lone surrogate.

    A chat's own name is the owner's, and the app shows it;  the client keeps it in its private note and relays it
    to the registry, and neither may hold a credential (owner rule:  user-supplied text is secret-scanned before it
    is persisted or relayed).  A name that is only a credential is dropped whole, and the chat waits to be named.

    The name is not cut short here:  it is the live title the hook compares with what the platform shows, so a
    title cut at the limit would rename the chat back to the cut name.  The cut belongs where a title is stored
    for the fleet, and the registry's own `clean_title` makes it there."""
    words = [w for w in tidy(text).split(" ") if w and not secretscan.scan(w)]
    line = " ".join(words)
    return "" if secretscan.scan(line) else line


def registry_words(text: object) -> tuple[str, str]:
    """(the words to register, the refusal code or "").

    The registry is the sheet the whole fleet reads, so the words it holds are English (owner, Nov 18, 2026) and
    carry no secret:  a name in another script is never registered, and a name with a credential in it is refused.
    The refusal names the field and the code, never the value, so the note can say what happened without saying
    what was in the name."""
    words = lettered_topic(text)
    if words and secretscan.scan(words):
        return "", "title_secret"
    return words, ""


def clean_title(text: object) -> str:
    """One line, at most TITLE_CHARS characters, cut at a word boundary, with any secret-shaped word dropped.

    A title is relayed to the registry and from there to the Fleet Reference sheet, and a first prompt can carry a
    pasted key, so every word goes through the fleet's secret scanner first; it reports only that a word matched.
    Control characters and lone surrogates (a title cut mid-emoji) are dropped too: neither survives an ssh command
    line or a JSON note."""
    words = [w for w in tidy(text).split(" ") if w and not secretscan.scan(w)]
    line = " ".join(words)
    if secretscan.scan(line):
        return ""
    if len(line) <= TITLE_CHARS:
        return line
    cut = line[:TITLE_CHARS].rsplit(" ", 1)[0]
    return (cut or line[:TITLE_CHARS]).rstrip(" ,;:-")


PROJECT_CHARS = 120
# A repo's own name:  starts with a letter or digit, then letters, digits, dot, dash or
# underscore.  Anything else is not a repo name, and the chat's project stays unknown.
PROJECT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}")


def clean_project(text: object) -> str:
    """A repo name as one safe word, or "" when what arrived is not one.

    A project is never shaped out of a title:  only a value that already looks like a repo's
    own name is relayed, and anything else leaves the chat's project unknown."""
    if not isinstance(text, str):
        return ""
    word = text.strip()
    if not word or len(word) > PROJECT_CHARS or not PROJECT_RE.fullmatch(word):
        return ""
    if secretscan.scan(word):
        return ""
    return word


def bare(title: object, labels: tuple[str, ...] | list[str] = ()) -> str:
    """A title without its leading letter, so "BC: Fix Login" and "Fix Login" carry the same words.

    With the chat's own letters (the one it holds and the ones it held) only those are dropped, so a title that opens
    with an acronym ("PR: Review") keeps it; without any, one or two capital letters before a colon are taken for a
    letter.  The no-letter mark ("??: ") always comes off, however many times it is there, so a chat that gets its
    letter later, or asks again, never carries "XX: ??: Words" or "??: ??: Words"."""
    line = UNLETTERED_PREFIX.sub("", one_line(title), count=1)
    if line in (UNLETTERED, UNLETTERED + ":"):
        return ""  # the name was cleared down to the mark alone
    held = [label for label in labels if label]
    if held:
        for label in held:
            qualified = re.match(r"^%s%s:" % (re.escape(label), LETTER_FORM), line)
            if qualified:
                if line == qualified.group(0):
                    return ""  # the name was cleared down to the letter alone
                if line.startswith(qualified.group(0) + " "):
                    return line[len(qualified.group(0)) + 1 :]
        return line
    if re.fullmatch(r"[A-Z]{1,2}%s:" % LETTER_FORM, line):
        return ""
    return LETTER_PREFIX.sub("", line, count=1) if LETTER_PREFIX.match(line) else line


def host_code(location: object) -> str:
    """The host code of a location ("mac" M, "server" S, "cloud" C, "aws" A), or "" for one this fleet does not name."""
    return HOST_CODES.get(str(location or "").strip().lower(), "")


def label_prefix(label: str, generation: int | None = None, location: object = None) -> str:
    """The title prefix a letter carries, the chat's whole identity (AFC-974):  the pair, the
    generation (1 when none is known, since every first generation is 1) and the host code, joined by periods, then
    a colon and a space:  "PP.2.S: ".  It is the token the chat's PR titles and post headers carry, without their
    hair spaces.  A location this fleet does not name adds no host code rather than a guessed one ("PP.2: ").  The
    no-letter mark carries neither:  a chat with no letter is "??: "."""
    if label == UNLETTERED:
        return UNLETTERED + ": "
    gen = (
        generation
        if isinstance(generation, int) and not isinstance(generation, bool) and generation >= 1
        else 1
    )
    shown = "%s.%d" % (label, gen)
    host = host_code(location)
    if host:
        shown += "." + host
    return shown + ": "


def compose(
    label: str, words: object, *, generation: int | None = None, location: object = None
) -> str:
    """The title a chat carries:  its whole identity prefix (`label_prefix`), then its words."""
    return "%s%s" % (label_prefix(label, generation, location), one_line(words) or PLACEHOLDER)


def note_prefix(note: Mapping[str, Any], label: str | None = None) -> str:
    """The title prefix for the label a note holds (or `label`), with the generation and the location that note
    holds.  The unlettered mark carries neither:  a chat with no letter has none to show."""
    label = str(note.get("label") or "") if label is None else label
    if label == UNLETTERED or not label:
        return UNLETTERED + ": "
    generation = note.get("generation")
    return label_prefix(
        label, generation if type(generation) is int else None, note.get("location")
    )


def compose_note(note: Mapping[str, Any], label: str, words: object) -> str:
    """The title for the label a note holds, carrying the generation and the host that note holds."""
    return "%s%s" % (note_prefix(note, label), one_line(words) or PLACEHOLDER)


def title_prefix(title: object) -> str:
    """The letter prefix at the head of a title, in any form it has carried ("AA: ", "AA.4: ", "AA.4.S: "), or the
    no-letter mark ("??: "), or "" when the title carries neither."""
    line = one_line(title)
    match = LETTER_PREFIX.match(line)
    if match:
        return match.group(0)
    return UNLETTERED + ": " if line.startswith(UNLETTERED + ": ") else ""


def carries_letter(title: object, labels: tuple[str, ...] | list[str] | set[str]) -> bool:
    """The title starts with one of `labels`, in any form a title has carried:  the pair alone ("AA: "), with its
    generation ("AA.4: ") or with its whole identity ("AA.4.S: "), or the bare letter and its colon ("AA:")."""
    line = one_line(title)
    for label in labels:
        if label and LABEL_RE.fullmatch(label):
            if re.match(r"^%s%s:(?: |$)" % (re.escape(label), LETTER_FORM), line):
                return True
    return False


def title_case(words: list[str]) -> str:
    """Title Case that leaves acronyms and mixed-case words (PR, iOS, AFC-564) alone and keeps short joining words
    lower case except at either end."""
    out = []
    last = len(words) - 1
    for i, raw in enumerate(words):
        word = raw.rstrip(".-")
        if not word:
            continue
        if any(ch.isupper() for ch in word[1:]) or any(ch.isdigit() for ch in word):
            out.append(word)
        elif 0 < i < last and word.lower() in SMALL_WORDS:
            out.append(word.lower())
        else:
            out.append(word[:1].upper() + word[1:])
    return " ".join(out)


def title_from_prompt(prompt: object) -> str:
    """A short title from a prompt's first line that has words, or "" when it has none.  Markup, code blocks, links
    and a leading slash command are dropped first, so a pasted block or "/review" does not become the title (the
    words after a slash command still can).  Partial tokens and unterminated blocks are discarded before scanning:
    a scan-window cut must not turn data the scanner would refuse into an innocuous-looking fragment."""
    whole = str(prompt or "")
    text = whole[:PROMPT_SCAN_CHARS]
    if len(whole) > len(text) and not whole[len(text)].isspace() and not text[-1:].isspace():
        text = re.sub(r"\S+$", "", text)
    text = re.sub(r"```.*?(?:```|\Z)", " ", text, flags=re.DOTALL)
    text = PROMPT_ARMOR.sub(" ", text)
    text = re.sub(r"<[^<>]{1,200}>", " ", text)
    text = re.sub(r"https?://\S+", " ", text)
    for line in text.splitlines():
        line = re.sub(r"^\s*/\S*", " ", line)
        words: list[str] = []
        kept: list[str] = []  # the line's tokens that are not secrets, in order
        dropped = False
        # Each whitespace-delimited token is scanned whole, then split into words: a token such as ghp_<key> must
        # not reach the scanner as the two harmless halves an underscore would cut it into.  It is scanned as the
        # last of the tokens kept before it, because the scanner's context rules need the keyword and the value
        # together ("api_key: <value>" is a secret only with "api_key:"); the value is dropped, never the line.
        for scanned, token in enumerate(line.split()):
            if len(words) >= TITLE_WORDS or scanned >= PROMPT_SCAN_WORDS:
                break
            context = " ".join([*kept[-SECRET_WINDOW:], token])
            opaque = any(
                any(ch.isalpha() for ch in match.group())
                for match in PROMPT_OPAQUE_RUN.finditer(token)
            )
            # A quoted JSON/Markdown label must carry the same context as an unquoted assignment.  Scan both
            # forms before splitting words, while preserving the original spelling of ordinary title words.
            if (
                opaque
                or secretscan.scan(context)
                or secretscan.scan(context.translate(PROMPT_QUOTES))
            ):
                dropped = True
                continue
            kept.append(token)
            words.extend(m.group() for m in WORD.finditer(token))
        del words[TITLE_WORDS:]
        while len(words) > 1 and words[-1].rstrip(".-").lower() in SMALL_WORDS:
            words.pop()  # "... Addressed From" reads cut off; end on a word that carries meaning
        if (
            dropped
            and words
            and all(
                word.translate(PROMPT_QUOTES).lower() in PROMPT_CREDENTIAL_WORDS for word in words
            )
        ):
            continue
        if words:
            return clean_title(title_case(words))
    return ""


# --------------------------------------------------------------------------------------------
# The registry side:  one registry API call per op
# --------------------------------------------------------------------------------------------
#
# operator_reopen, SpaceLost and _last_letter below are the assigner's own helpers, not a client path:  the registry
# CLI (operator_registry) imports them from here for a reopen.  with_registry_env is the wake delivery's
# (claude_wake), not the letter client's:  the letter client reads the API's address and key from its environment or
# from Infisical (`registry_api`), never from a host file.


def valid_platform(platform: object) -> bool:
    return isinstance(platform, str) and bool(PLATFORM_RE.fullmatch(platform))


def resolve_pick(OR: Any, pick: str) -> str:
    """The letter pick to ask for: "auto" is the main-chat order (`primary`) when the registry has it, else the
    lowest free pair."""
    if pick != "auto":
        return pick
    return "primary" if "primary" in tuple(getattr(OR, "LETTER_PICKS", ())) else "lowest"


def _accepts(fn: Any, name: str) -> bool:
    import inspect

    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


#: The names the registry has used for "the chat that started this one", in the order they are tried.
PARENT_PARAMS = ("parent_session_id", "parent")


class SpaceLost(RuntimeError):
    """A reopen would give a chat that held a pair a single letter: the registry's `reopen` does not keep the space."""


def _last_letter(db: str, record_id: str) -> tuple[str, bool]:
    """(the letter a chat held last, whether another live chat of the platform holds it now), read-only like
    `_open_rows`: mode=rw so a hot journal can be recovered, and never a create."""
    import sqlite3
    from pathlib import Path

    conn = sqlite3.connect("%s?mode=rw" % Path(os.path.abspath(db)).as_uri(), uri=True)
    try:
        row = conn.execute(
            "SELECT letter, platform FROM alias_assignments WHERE record_id = ? ORDER BY assigned_at DESC LIMIT 1",
            (record_id,),
        ).fetchone()
        if row is None:
            return "", False
        taken = conn.execute(
            "SELECT 1 FROM alias_assignments WHERE platform = ? AND letter = ? AND retired_at IS NULL",
            (row[1], row[0]),
        ).fetchone()
        return row[0], taken is not None
    finally:
        conn.close()


def operator_reopen(
    OR: Any,
    db: str,
    reg: Any,
    record_id: str,
    *,
    actor: str,
    source: str,
    pick: str,
    parent: str = "",
) -> tuple[str, int, str]:
    """Give a closed chat a letter again (`SessionRegistry.reopen`), with the pick and parent when it takes them.

    A chat that held a pair comes back with a pair.  A `reopen` that predates pair letters (it takes no `pick`) gives
    the chat its old pair back when that is free, which is right, and allocates from the single letters when it is
    not, which would title the chat "A: ..." on a platform where every other chat has a pair.  That second case is
    refused before anything is written (SpaceLost): the chat waits for a letter until the Mac's registry is the
    pair-aware one, and nothing is left behind in its history to answer for a letter it never had."""
    kwargs: dict[str, Any] = dict(actor=actor, source=source)
    if _accepts(reg.reopen, "pick"):
        kwargs["pick"] = pick
    else:
        previous, taken = _last_letter(db, record_id)
        if len(previous) == 2 and taken:
            raise SpaceLost(
                "the pair %s went to another chat, and this registry reopens into single letters"
                % previous
            )
    for name in PARENT_PARAMS:
        if parent and _accepts(reg.reopen, name):
            kwargs[name] = parent
            break
    return reg.reopen(record_id, **kwargs)


#: The registry's own sentence for a session it does not hold, raised by its mutation functions
#: ("session ... is not registered on ...; register it first") and rendered by the API as the
#: call's error.  The client folds it back to NO_REGISTRATION, the answer the hook reads as "no registration for this
#: chat".
_NOT_REGISTERED_MARK = "is not registered on"


#: How long one registry API call from a hook may take.  The hooks carry budgets of 15 to
#: 20 seconds (HOOK_TIMEOUTS) and a registration chains at most three calls (register, reopen,
#: update), so one call gets three seconds:  the chain's worst case stays inside the tightest
#: budget, and a healthy call to the listener answers in well under a second.  A
#: platform whose runtime stops its hook sooner than that budget allows declares its own deadline  (PlatformSpec.call_timeout), and no other platform's call is shortened by it.  An
#: unsettled parent is registered first, at most once per RETRY_SECONDS (`_ensure_parent`), and the
#: ancestor walk may spend only what the row's own hook budget leaves after this chain is reserved
#: out of it (PlatformSpec.hook_budget).  The batch callers of
#: registry_api (the operator-registry CLI) keep its longer default.
_API_TIMEOUT = 3
#: The calls one registration makes:  the register, the reopen that may follow it, and the title
#: update that carries the lettered title.  A chat's own registration and an ancestor's are the same
#: call, so one number describes both:  the chat's own chain is reserved out of the row's hook
#: budget, and the ancestor walk may spend what is left of it.
REGISTER_CALLS = 3
#: The seconds a hook has before its runtime stops it, when a row declares none of its own:  the
#: tightest of the shared budgets (HOOK_TIMEOUTS).  The ancestor walk may spend what is left of this
#: after the chat's own chain is reserved out of it.
SHARED_HOOK_BUDGET = min(HOOK_TIMEOUTS.values())
#: The floor and the cap of a per-call timeout derived from a hook budget (AFC-816).  The floor:  a call given
#: less than a second is a call that cannot answer, so a budget too small to share still gives each call one
#: second, and the chain, not the call, is what overruns.  The cap:  a derived timeout never exceeds the shared
#: one, so a platform with a generous budget keeps the timeout every platform already runs with, and derivation
#: only ever shortens a call.
API_TIMEOUT_FLOOR = 1
API_TIMEOUT_CAP = _API_TIMEOUT


def tightest_budget(timeouts: Mapping[str, int]) -> int:
    """The tightest of a platform's installed hook timeouts, in seconds (0 when it installs none):  the budget an
    adapter wires into its spec (`hook_budget`) from the very timeouts its installer writes, so the installed
    hook file and the spec can never disagree about the budget."""
    values = [
        int(v)
        for v in timeouts.values()
        if isinstance(v, int) and not isinstance(v, bool) and v > 0
    ]
    return min(values) if values else 0


def registry_call_timeout(spec: PlatformSpec) -> int:
    """How long one registry call from this platform's hook may take, in seconds (AFC-816).

    A row that declares its own deadline (`call_timeout`) keeps it.  Otherwise the timeout is derived from the
    platform's own hook budget:  the tightest installed hook budget (`hook_budget`, wired from the adapter's
    installed timeouts) divided by the longest chain a hook makes (REGISTER_CALLS), floored at
    API_TIMEOUT_FLOOR and capped at API_TIMEOUT_CAP, so the chain's worst case fits inside the budget the
    platform's runtime actually allows.  A row with no budget of its own keeps the shared timeout unchanged."""
    if spec.call_timeout:
        return spec.call_timeout
    budget = spec.hook_budget
    if not budget or budget <= 0:
        return _API_TIMEOUT
    return max(API_TIMEOUT_FLOOR, min(API_TIMEOUT_CAP, budget // REGISTER_CALLS))


#: The calls one ancestor's best-effort registration makes are the calls any registration makes
#: (REGISTER_CALLS):  its register, the reopen that may follow it when the registry says that
#: ancestor is closed, and the title update that carries the lettered title.  An ancestor that was
#: registered before and came back closed is exactly the ancestor this path registers,  so the
#: reopen and the update are on it.  That is the worst case, and what bounds the walk is the time
#: it may spend (walk_allowance), not a count of calls.
REGISTRY_ENV_SUBPATH = os.path.join(".local", "bin", "operator-registry-env")


def with_registry_env(env: Mapping[str, str]) -> Mapping[str, str]:
    """Return `env` enriched from `$HOME/.local/bin/operator-registry-env` when it names no registry API URL.

    The wake delivery's helper (claude_wake), not the letter client's:  the letter client never reads this file.  It
    reads configuration only, never a store:  with nothing found, the call answers `not_configured`."""
    from . import registry_api as RA

    if RA.base_url(env):
        return env
    home = _text(env.get("HOME"))
    if not home:
        return env
    path = os.path.join(home, REGISTRY_ENV_SUBPATH)
    if not os.path.isfile(path):
        return env
    names = (RA.URL_ENV, RA.PRINCIPAL_ENV, RA.KEY_VAR)
    script = (
        '. "$1" >/dev/null 2>&1 || true\n'
        "for k in %s; do\n"
        '  eval "v=\\${$k:-}"\n'
        '  [ -n "$v" ] && printf "%%s=%%s\\0" "$k" "$v"\n'
        "done\n"
        "exit 0\n"
    ) % " ".join(names)
    try:
        proc = subprocess.run(
            ["/bin/sh", "-c", script, "operator-registry-env", path],
            env=dict(env),
            capture_output=True,
            timeout=5,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return env
    if proc.returncode != 0 or not proc.stdout:
        return env
    merged = dict(env)
    for item in proc.stdout.split(b"\0"):
        if not item or b"=" not in item:
            continue
        k, _, v = item.partition(b"=")
        try:
            key_str = k.decode("utf-8")
            val_str = v.decode("utf-8").strip()
        except UnicodeDecodeError:
            continue
        if val_str and not _text(merged.get(key_str)):
            merged[key_str] = val_str
    return merged


def _call_api(
    env: Mapping[str, Any],
    op: str,
    params: Mapping[str, Any],
    timeout: int = 0,
    api_call: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The ``timeout`` bounds remote registry transport only; an injected adapter is synchronous local work."""
    from . import registry_api

    if api_call is not None:
        return api_call(env, op, params)
    return registry_api.call(env, op, params, timeout=timeout or _API_TIMEOUT)


def _api_error(answer: Mapping[str, Any]) -> dict[str, Any] | None:
    """The answer itself when it carries an error, folded when the error is the registry saying
    the session is not registered;  None when it carries none."""
    if "error" not in answer:
        return None
    # The API names this refusal with the code not_registered as well as with the registry's
    # sentence, and its other sentences ("no session with this identity") carry no mark to
    # match, so the fold checks the code first.
    if answer.get("code") == "not_registered" or _NOT_REGISTERED_MARK in str(
        answer.get("error") or ""
    ):
        return {"error": NO_REGISTRATION}
    return dict(answer)


def _api_identity(args: Any, sid: str) -> dict[str, Any]:
    return {
        "platform": args.platform,
        "location": args.location,
        "scope": SCOPE,
        "session_id": sid,
    }


#: The tail of the refusal a chat reads when every main-chat pair is live (`refused_text`), which `refused` matches.
REFUSED_TAIL = "the Operator refused this chat a letter"


def refused_text(OR: Any, platform: str, limit: int = 0) -> str:
    """What a chat reads when every main-chat pair is live:  the limit is the 26 doubled pairs, not every pair."""
    limit = limit or len(getattr(OR, "PRIMARY_ORDER", ())) or 26
    return "all %d %s main-chat pairs (AA to ZZ) are live:  %s" % (limit, platform, REFUSED_TAIL)


def _register_api(
    OR: Any,
    env: Mapping[str, str],
    args: Any,
    sid: str,
    timeout: int = 0,
    api_call: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Register one chat through the registry API:  resume it, or reopen it when it comes back closed.

    The registry's register answers for a fresh chat and for a resume (its resume stamps the session seen), a
    resumed-closed chat is reopened, and a resumed or reopened chat that arrived with a title has the title carried
    over, because register keeps an existing record's old title.  A client sweeps nothing and evicts nothing:
    reclaiming letters is the assigner's own sweep, and an exhausted space answers with the assigner's refusal (the
    chat is then a "??" chat) instead of this hook closing another chat to make room."""
    title = clean_title(args.title)
    project = clean_project(getattr(args, "project", ""))
    pick = resolve_pick(OR, args.letter_pick)
    parent = ""
    if args.parent_session_id:
        try:
            parent = SI.check(args.parent_session_id, "the parent session id")
        except ValueError:
            parent = ""  # not a session id, so no parent: the chat is picked like a main chat
    params: dict[str, Any] = {
        **_api_identity(args, sid),
        "seat": args.seat,
        "source": args.source,
        "title": title,
        "letter_space": args.letter_space,
        "letter_pick": pick,
    }
    if args.location == "aws":
        # No always-on receiver.  Never advertise the server daemon as this chat's transport.
        params["wake_capability"] = OR.WAKE_NONE
        # The managed side derives the native locator from the adapter and the
        # validated ID.  An SSH caller cannot supply an arbitrary URL or update.
        form = getattr(load_adapter(args.platform), "THREAD_LINK_FORM", "")
        if form:
            params["thread_link"] = form.format(sid=sid)
    if parent:
        params["parent_session_id"] = parent
    if project:
        params["project"] = project
    out = _call_api(env, "register", params, timeout=timeout, api_call=api_call)
    if out.get("code") == "labels_exhausted":
        return {"error": refused_text(OR, args.platform), "code": "labels_exhausted", "swept": 0}
    error = _api_error(out)
    if error is not None:
        return error
    if out.get("outcome") == "resumed_closed":
        reopen_params: dict[str, Any] = {
            "record_id": out["record_id"],
            "actor": args.seat,
            "source": args.source,
            "letter_pick": pick,
        }
        if parent:
            reopen_params["parent_session_id"] = parent
        reopened = _call_api(env, "reopen", reopen_params, timeout=timeout, api_call=api_call)
        if reopened.get("code") == "labels_exhausted":
            return {
                "error": refused_text(OR, args.platform),
                "code": "labels_exhausted",
                "swept": 0,
            }
        if reopened.get("code") == "space_lost":
            return {
                "error": "this registry cannot give a closed chat a pair letter again yet",
                "code": "space_lost",
                "swept": 0,
            }
        error = _api_error(reopened)
        if error is not None:
            return error
        out = {
            **out,
            "label": reopened["label"],
            "generation": reopened["generation"],
            "previous": reopened["previous"],
            "outcome": "reopened",
            "title_display": OR.display_title(reopened["label"], title),
        }
    carried = ({"title": title} if title else {}) | ({"project": project} if project else {})
    if "thread_link" in params:
        carried["thread_link"] = params["thread_link"]
    if carried and out.get("outcome") in ("resumed", "reopened"):
        updated = _call_api(
            env,
            "update",
            {**_api_identity(args, sid), **carried},
            timeout=timeout,
            api_call=api_call,
        )
        error = _api_error(updated)
        if error is not None:
            return error
        # The register answer above still names the title the record already carried, on a
        # reopen as on a resume;  the update's answer names the one just set, as the local
        # path's does.
        out = {**out, "title": updated.get("title"), "title_display": updated.get("title_display")}
    out["swept"] = 0
    out["evicted"] = 0
    return out


def _on_record_api(
    OR: Any, env: Mapping[str, str], args: Any, sid: str, timeout: int = 0
) -> dict[str, Any]:
    """title, touch, close and show for one chat through the registry API.

    No record is NO_REGISTRATION and a closed one is retired, before any op writes.  The API's ops are addressed by
    identity and answer in the registry's own words, so this path probes with the touch op:  a touch stamps a live
    session seen, answers outcome "closed" for a closed one without writing anything, and refuses a session the
    registry does not hold.  A current registry's touch answer also names the letter and generation, and this path
    passes them on (`_touch_answer`); an older registry's names neither, and the answer then carries the record id
    alone, which the hook reads as no change."""
    identity = _api_identity(args, sid)
    if args.op == "show":
        # The API has no show op:  `held` answers the letter side of the record (its id and
        # the letters it has held), which is what a show is asked for.
        held = _call_api(env, "held", identity, timeout=timeout)
        if "error" in held:
            if held.get("code") == "not_registered":
                return {"error": NO_REGISTRATION}
            return dict(held)
        shown = {
            "record_id": held.get("record_id", ""),
            "label": held.get("label", ""),
            "letters": held.get("letters", []),
            "found": True,
        }
        if shown["label"]:
            # The rest of the row (its seat and title) from the letter's own live holder, when that is this record:
            # a caller that closes only what is its own (the fx sync) reads the seat here.
            row = _call_api(
                env,
                "resolve",
                {"platform": args.platform, "letter": shown["label"]},
                timeout=timeout,
            )
            if "error" not in row and row.get("record_id") == shown["record_id"]:
                shown.update({k: row[k] for k in ("seat", "title", "generation") if k in row})
        return shown
    if args.op == "close":
        out = _call_api(
            env,
            "close",
            {**identity, "reason": "session ended", "source": args.source},
            timeout=timeout,
        )
        error = _api_error(out)
        if error is not None:
            return error
        if out.get("outcome") == "already_closed":
            return {"retired": True, "record_id": out.get("record_id", "")}
        return {"closed": bool(out.get("closed")), "label": out.get("label", "")}
    if args.op == "issues":
        return record_issues_api(env, identity, args.issues, timeout=timeout)
    probe = _call_api(env, "touch", identity, timeout=timeout)
    error = _api_error(probe)
    if error is not None:
        return error
    if probe.get("outcome") == "closed":
        return {"retired": True, "record_id": probe.get("record_id", "")}
    title = clean_title(args.title) if args.op == "title" else ""
    if args.op == "touch" or not title:
        return _touch_answer(probe)
    updated = _call_api(env, "update", {**identity, "title": title}, timeout=timeout)
    error = _api_error(updated)
    if error is not None:
        return error
    out = {
        "ok": True,
        "label": updated.get("label", ""),
        "generation": updated.get("generation"),
    }
    if updated.get("record_id"):
        out["record_id"] = updated[
            "record_id"
        ]  # as a touch's answer carries it, for the hook's note
    return out


def _touch_answer(probe: Mapping[str, Any]) -> dict[str, Any]:
    """The registry side's answer to a touch that found a live session, from the API's touch answer.

    The letter and generation go on when the registry named a letter, so the hook can follow a letter
    the registry changed in place.  A registry from before the touch named them answers without
    them, and so does this answer: the hook reads a missing letter as no change."""
    out: dict[str, Any] = {"ok": True, "record_id": probe.get("record_id", "")}
    if probe.get("label"):
        out["label"] = probe["label"]
        if probe.get("generation") is not None:
            out["generation"] = probe["generation"]
    return out


def live_report(
    spec: PlatformSpec,
    env: Mapping[str, str],
    *,
    seat: str = "",
    where: str = "",
) -> dict[str, str] | None:
    """The chats this host still holds open, with the host's own last-activity time for each.

    The adapter answers from its own store,  so the report is the host's own answer and not the
    registry's guess.  A chat the adapter leaves out is a chat it does not hold,  and a chat it
    names with an old time is one it has not touched for longer than the window.  A platform with
    no such adapter reports nothing at all:  the registry then treats the host as unverified and
    keeps its letters,  which is the safe way round (AFC-878).

    None means the host could not answer:  it has no adapter,  its store cannot be read,  or its
    store holds more chats than one report may name.  An empty map means the host answered and
    holds nothing.  The two are not the same thing:  a report of nothing is a statement that
    every chat on this host ended,  and a store that could not be read must never say that.

    With a seat and a location,  the report carries the chats that hold a letter only:  the sweep
    can only recycle a letter,  and a chat with no letter has none to recycle (AFC-923)."""
    if spec.live_chats is None:
        return None
    try:
        answer = spec.live_chats(env)
    except Exception:  # a store that cannot be read is a host that cannot answer
        return None
    if answer is None:  # the adapter read its store and could not answer
        return None
    live: dict[str, str] = {}
    for sid, stamp in dict(answer or {}).items():
        key = str(sid or "").strip()
        if not key or len(key) > 200:
            continue
        text = str(stamp or "").strip()
        if not text:
            continue
        live[key] = text
    if not seat or not where:
        return live
    held = lettered_ids(env, seat, spec.platform, where)
    if held is None:
        # The host cannot say which of its chats hold a letter,  so it cannot say which of them it
        # still holds open:  it reports nothing,  and the registry keeps its letters.
        return None
    return {sid: stamp for sid, stamp in live.items() if sid in held}


def _report_live_api(env: Mapping[str, str], args: Any, timeout: int = 0) -> dict[str, Any]:
    """The `report-live` op:  one call that names the chats this host still holds open,  and has
    the registry remember them.

    The report is the host's own answer about its own chats,  so the sweep can ask it instead of
    guessing that a quiet chat is over.  A platform with no live-chat adapter reports nothing,  and
    says so:  the registry then keeps that host's letters rather than treating the silence as
    evidence that the chats ended (AFC-878)."""
    spec = load_spec(args.platform)
    if spec is None:
        return {"error": "%r is not a platform this side writes" % args.platform}
    if spec.live_chats is None:
        return {
            "error": "%s has no live-chat report,  so this host cannot say which chats are open"
            % spec.platform
        }
    seat = spec.seat_for({}, env)
    live = live_report(spec, env, seat=seat, where=str(args.location or "").strip().lower())
    if live is None:
        # The host could not answer,  so it does not report:  a report of nothing would tell
        # the sweep that every chat on this host ended.
        return {
            "error": "%s could not read its chat store,  so this host cannot say which chats are open"
            % spec.platform
        }
    out = _call_api(
        env,
        "report-live",
        {
            "platform": args.platform,
            "location": args.location,
            "live": live,
        },
        timeout=timeout,
    )
    if "error" in out:
        return dict(out)
    # The registry's own count is the one that says what was stored:  an entry whose time the
    # registry could not read is dropped there,  so the client does not count it.
    return {
        "ok": True,
        "count": int(out.get("count") or 0),
        "reported_at": out.get("reported_at", ""),
    }


def _report_gone_api(env: Mapping[str, str], args: Any, timeout: int = 0) -> dict[str, Any]:
    """The `report-gone` op:  one call that names the chats of one platform and host that are gone for good, and
    has the assigner close their rows.

    The list is JSON, and every entry must be a session id:  a list with anything else in it is refused whole,
    before any call.  An empty list makes no call.  The answer names the session ids whose rows were closed now
    (`gone`) and the letter each one held (`labels`);  a chat whose row was closed already, or that was never
    registered at that location, is simply not among them.  `kept` names the chats the assigner left open
    because their hook ran lately:  a chat in use is not gone, whoever says so (an assigner from before that
    rule names none).  A refusal is the assigner's own answer, with its `code` (`gone_share_exceeded`) and `allowed_now`."""
    # Bounded before it is parsed:  the argument is text from a command line, and the parser reads all of it.  500 ids of a
    # session id's length are well under the cap.  Every refusal names the field and never echoes what was given.
    raw = args.gone if isinstance(args.gone, str) else ""
    if len(raw.encode("utf-8", "surrogatepass")) > GONE_JSON_BYTES:
        return {"error": "the gone list is longer than %d bytes" % GONE_JSON_BYTES}
    try:
        named = json.loads(raw)
    except (ValueError, RecursionError):
        named = None
    if not isinstance(named, list):
        return {"error": "the gone list must be a JSON list of session ids"}
    if len(named) > GONE_REPORT_IDS:
        return {"error": "one report names at most %d chats" % GONE_REPORT_IDS}
    ids: list[str] = []
    for item in named:
        if not isinstance(item, str):  # a nested list or object, a number, null:  not a session id
            return {"error": "the gone list holds an entry that is not a session id"}
        try:
            sid = SI.check(item, "a gone session id")
        except ValueError:
            return {"error": "the gone list holds an entry that is not a session id"}
        if sid not in ids:
            ids.append(sid)
    if len(ids) > GONE_REPORT_IDS:
        return {"error": "one report names at most %d chats" % GONE_REPORT_IDS}
    if not ids:
        return {"ok": True, "gone": [], "count": 0}
    out = _call_api(
        env,
        "report-gone",
        {
            "platform": args.platform,
            "location": args.location,
            "scope": SCOPE,
            "native_session_ids": ids,
        },
        timeout=timeout,
    )
    if "error" in out:
        return dict(out)
    # The answer is the assigner's, but every value is typed before it is used:  an id is a string, a letter is a string of
    # the letter shape (anything else is no letter), and a list that is not a list is none.
    closed = out.get("closed")
    labels = {}
    for row in closed if isinstance(closed, list) else []:
        sid = row.get("native_session_id") if isinstance(row, Mapping) else None
        if not isinstance(sid, str) or not sid or len(sid) > 200:
            continue
        label = row.get("label")
        labels[sid] = label if isinstance(label, str) and LABEL_RE.fullmatch(label) else ""
    kept_ids = out.get("kept")
    kept = [sid for sid in (kept_ids if isinstance(kept_ids, list) else []) if isinstance(sid, str)]
    return {
        "ok": True,
        "gone": sorted(labels),
        "count": len(labels),
        "labels": labels,
        "kept": sorted(kept),
    }


def _make_parser() -> Any:
    import argparse

    class Refused(ValueError):
        pass

    class Parser(argparse.ArgumentParser):
        def error(self, message: str) -> Any:
            raise Refused(message)

        def exit(self, status: int = 0, message: str | None = None) -> Any:
            raise Refused(message or "exit")

    parser = Parser(prog=ENTRY + " registry", add_help=False, allow_abbrev=False)
    parser.refused = Refused  # type: ignore[attr-defined]
    parser.add_argument(
        "op",
        choices=(
            "register",
            "title",
            "touch",
            "close",
            "show",
            "issues",
            "report-gone",
            "report-live",
        ),
    )
    parser.add_argument("--platform", required=True)
    parser.add_argument("--location", required=True, choices=REGISTRY_LOCATIONS)
    parser.add_argument("--session-id", default="")  # every op but report-gone is about one chat
    parser.add_argument("--seat", default="")
    parser.add_argument("--title", default="")
    parser.add_argument("--project", default="")
    parser.add_argument("--issues", default="[]")  # the `issues` op's list, as JSON (AFC-694)
    parser.add_argument("--end-reason", default="")
    parser.add_argument("--gone", default="[]")  # the `report-gone` op's session ids, as JSON
    parser.add_argument("--source", default="")
    parser.add_argument("--parent-session-id", default="")
    parser.add_argument("--letter-space", default="double", choices=("single", "double"))
    parser.add_argument(
        "--letter-pick", default="auto", choices=("auto", "lowest", "oldest", "primary")
    )
    return parser


def registry_main(
    argv: list[str],
    *,
    env: Mapping[str, str],
    stdout: TextIO,
    now: float | None = None,
    call_timeout: int = 0,
    api_call: Callable[..., dict[str, Any]] | None = None,
) -> int:
    """`registry OP --platform P --location L --session-id S [--seat SEAT] [--title T] [--source SRC]
    [--parent-session-id PID] [--letter-space single|double] [--letter-pick PICK]`, one JSON line out.  The
    `report-gone` op names no one chat:  it takes `--gone` (a JSON list of session ids) and no `--session-id`.

    One call to the one assigner, the registry API (`registry_api`), and nothing else:  no local file is opened and
    none is created.  The exit status is 0 for an answer, 2 for bad arguments, 4 for a refused request and 5 for an
    answer that carries an error, among them a host with no API configured (`not_configured`) and a registry that
    did not answer."""
    from . import operator_registry as OR

    parser = _make_parser()
    try:
        args = parser.parse_args(argv)
    except parser.refused:
        return _emit(stdout, {"error": "bad arguments"}, 2)
    if not valid_platform(args.platform):
        return _emit(stdout, {"error": "%r is not a platform this side writes" % args.platform}, 2)
    args.platform = OR.normalize_platform(args.platform)
    args.seat = I.canonical_seat(args.seat)
    if args.op == "register" and not I.valid_seat(args.seat):
        return _emit(stdout, {"error": "a registration needs a seat"}, 2)
    args.seat = args.seat or "OPERATOR"
    args.source = args.source.strip() or "platform-letter:" + args.platform
    if args.op not in ("report-gone", "report-live") and not args.session_id:
        return _emit(stdout, {"error": "bad arguments"}, 2)
    try:
        if args.op == "report-gone":
            out = _report_gone_api(env, args, timeout=call_timeout)
        elif args.op == "report-live":
            out = _report_live_api(env, args, timeout=call_timeout)
        else:
            sid = SI.check(args.session_id, "the session id")
            if args.op == "register":
                out = _register_api(OR, env, args, sid, timeout=call_timeout, api_call=api_call)
            else:
                out = _on_record_api(OR, env, args, sid, timeout=call_timeout)
    except ValueError as exc:
        return _emit(stdout, {"error": "%s: %s" % (type(exc).__name__, str(exc)[:200])}, 4)
    except (KeyError, TypeError):
        # A registry answer too short to fold (a key the orchestration reads is not there) is a failed call,
        # answered the same way:  an error, never a traceback.
        return _emit(stdout, {"error": "the registry answer was incomplete"}, 5)
    return _emit(stdout, out, 0 if "error" not in out else 5)


def _emit(stdout: TextIO, payload: Mapping[str, Any], code: int) -> int:
    stdout.write(json.dumps(payload, sort_keys=True) + "\n")
    return code


# --------------------------------------------------------------------------------------------
# The hook side (runs in every chat, on the Mac and on the server)
# --------------------------------------------------------------------------------------------


def _last_json(text: str) -> dict[str, Any] | None:
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            return value if isinstance(value, dict) else None
    return None


_ANSWER_TYPES = {
    "error": str,
    "outcome": str,
    "label": str,
    "record_id": str,
    "previous": str,
    "title_display": str,
}


def _answer(value: dict[str, Any] | None) -> dict[str, Any]:
    """A registry answer whose fields have the shapes the hook reads, or an error that says it did not: every named
    field has its type, a label is "" or one or two letters A-Z, and a generation is a positive whole number."""
    if value is None:
        return {"error": "the registry gave no answer"}
    for key, kind in _ANSWER_TYPES.items():
        if key in value and not isinstance(value[key], kind):
            return {"error": "the registry answer has a malformed %s" % key}
    label = value.get("label")
    if label and not LABEL_RE.fullmatch(label):
        return {"error": "the registry answer has a malformed label"}
    gen = value.get("generation")
    if gen is not None and (isinstance(gen, bool) or not isinstance(gen, int) or gen < 1):
        return {"error": "the registry answer has a malformed generation"}
    return value


Transport = Callable[[list[str]], Mapping[str, Any]]


# SSH carries one structured request to the managed client.  Only the server
# binds the signing credential.  Titles and other chat data never enter argv.
_REGISTRY_SSH_COMMAND = "~/.local/bin/platform-letter registry-stdin"
_REGISTRY_REQUEST_LIMIT = 16384
_REGISTRY_MAX_ARGS = 64
_REGISTRY_REPLY_LIMIT = 65536


def _registry_json(raw: str | bytes, *, byte_limit: int, max_depth: int, max_nodes: int) -> Any:
    """Bound the wire data before decoding JSON.  Only the JSON decoder interprets its values."""
    if len(raw) > byte_limit or (isinstance(raw, str) and len(raw.encode("utf-8")) > byte_limit):
        raise ValueError("registry message too large")
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    # In a valid document each container contributes at most one first child
    # plus one child per comma.  Count even an empty container's first slot.
    depth, nodes = 0, 1
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{,":
            nodes += 1
            if char != ",":
                depth += 1
            if nodes > max_nodes or depth > max_depth:
                raise ValueError("registry message too complex")
        elif char in "]}":
            depth -= 1
            if depth < 0:
                raise ValueError("unbalanced registry message")
    return json.loads(text)


def _forwardable(argv: object) -> bool:
    if not isinstance(argv, list) or len(argv) > _REGISTRY_MAX_ARGS:
        return False
    if not all(isinstance(s, str) and "\0" not in s for s in argv):
        return False
    if sum(map(len, argv)) > _REGISTRY_REQUEST_LIMIT:
        return False
    parser = _make_parser()
    try:
        args = parser.parse_args(argv)
        if args.op == "issues":
            # The issue list is itself JSON inside a single argument.
            issues = _registry_json(
                args.issues, byte_limit=_REGISTRY_REQUEST_LIMIT, max_depth=2, max_nodes=64
            )
            if not isinstance(issues, list):
                return False
    except (ValueError, RecursionError):
        return False
    spec = load_spec(args.platform)
    return bool(
        args.location == "aws"
        and spec
        and args.location in spec.locations
        and args.seat == spec.seat
        and args.source == spec.source
        and (
            args.op in {"register", "show", "touch", "title", "issues"}
            or (
                args.op == "close"
                and "end" in spec.events.values()
                and (spec.close_reasons is None or args.end_reason in spec.close_reasons)
            )
        )
        and args.session_id
        and args.letter_space == "double"
        and args.letter_pick == "auto"
        and not any(secretscan.scan(s) for s in argv)
    )


def registry_stdin(stdin: TextIO, stdout: TextIO, env: Mapping[str, str]) -> int:
    """Accept only a bounded request from an interactive host, through the regular registry parser."""
    try:
        raw = getattr(stdin, "buffer", stdin).read(_REGISTRY_REQUEST_LIMIT + 1)
        argv = _registry_json(
            raw, byte_limit=_REGISTRY_REQUEST_LIMIT, max_depth=1, max_nodes=_REGISTRY_MAX_ARGS + 1
        )
    except (ValueError, RecursionError):
        argv = None
    if not _forwardable(argv):
        return _emit(stdout, {"error": "registry request refused"}, 2)
    return registry_main(argv, env=env, stdout=stdout, call_timeout=4)


# One wall-clock allowance across every registry operation in a hook.  A loaded
# Windows host can spend eleven seconds on the first Tailscale round trip.
REGISTRY_SSH_SECONDS = 15


class _RegistrySSH:
    def __init__(self, destination: str, env: Mapping[str, str]) -> None:
        if not MAC_SSH_RE.fullmatch(destination):
            raise ValueError("invalid registry SSH destination")
        self.destination = destination
        self.env = env
        self.deadline = time.monotonic() + REGISTRY_SSH_SECONDS

    def __call__(self, argv: list[str], *, ancestor_timeout: int = 0) -> Mapping[str, Any]:
        if not _forwardable(argv):
            return {"error": "registry request refused"}
        payload = json.dumps(argv, ensure_ascii=True)
        if len(payload) > _REGISTRY_REQUEST_LIMIT:
            return {"error": "registry request refused"}
        remaining = self.deadline - time.monotonic()
        if ancestor_timeout:
            # Ancestor lookups share three seconds.  Reserve a full slow hop
            # for the thread that actually started this hook.
            remaining = min(float(ancestor_timeout), remaining - (REGISTRY_SSH_SECONDS - 3))
        if remaining <= 0:
            return {"error": "registry SSH unavailable"}
        executable = "tailscale"
        if sys.platform == "win32":
            # Never resolve an executable from the project's working directory.
            root = self.env.get("ProgramFiles") or self.env.get("PROGRAMFILES")
            if not root or not os.path.isabs(root):
                return {"error": "registry SSH unavailable"}
            executable = os.path.join(root, "Tailscale", "tailscale.exe")
        try:
            result = subprocess.run(
                [executable, "ssh", self.destination, _REGISTRY_SSH_COMMAND],
                input=payload.encode("ascii"),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=child_process_env(self.env),
                timeout=remaining,
                check=False,
            )
            answer = _registry_json(
                result.stdout, byte_limit=_REGISTRY_REPLY_LIMIT, max_depth=16, max_nodes=1000
            )
        except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
            return {"error": "registry SSH unavailable"}
        if not isinstance(answer, dict) or (result.returncode and "error" not in answer):
            return {"error": "registry SSH unavailable"}
        return _answer(answer)


def registry_ssh(destination: str, env: Mapping[str, str]) -> Transport:
    """Create one transport per hook invocation for the explicitly selected host."""
    return _RegistrySSH(destination, env)


def _sync_folder(folder: str) -> None:
    """Flush a folder to disk after a file was renamed into it, so the rename itself survives a crash:  the file's
    own fsync covers its bytes, not the folder entry that names it."""
    if os.name == "nt":
        # The file was flushed before replacement.  Windows has no POSIX directory descriptors.
        return
    dir_fd = os.open(folder, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _safe_note(note: Mapping[str, Any]) -> dict[str, Any]:
    """The note as it is written, with no credential in the words it keeps.

    The note is where a chat's words are kept, so a word that looks like a credential never reaches
    the disk:  a field that is one is dropped whole, and a field with a credential-shaped word in it
    keeps the rest.  The refusal names the field the hit came from and never the value (owner rule:
    user-supplied text is secret-scanned before it is persisted, logged or relayed)."""
    safe = dict(note)
    refused = ""
    for field in ("title", "want", "shown", "inherited"):
        value = safe.get(field)
        if not isinstance(value, str) or not value:
            continue
        parts = [word for word in value.split(" ") if word]
        if secretscan.scan(value) and parts and all(secretscan.scan(word) for word in parts):
            # Every word in the field is a credential:  it goes whole, and the code says which field it was.
            safe[field] = ""
            refused = "%s_secret" % field
            continue
        cleaned = chat_name(value)
        if cleaned == value:
            continue
        if any(secretscan.scan(word) for word in parts):
            # The field holds a credential among other words:  the credential goes, the rest stays.
            refused = "%s_secret" % field
        safe[field] = cleaned
    if refused:
        safe["title_refused"] = refused
    return safe


class Chat:
    """One chat, as the hook sees it: its spec, location and session id, its note, and the way to its registry.

    `transport` replaces the registry call with a callable that takes the registry side's argv and answers with its
    JSON (a test's fake registry); without one the registry side runs in process and makes its one API call.  An
    empty `where` is a host that did not state its fleet location:  every call answers an error, so the chat is a
    "??" chat until its host says where it is."""

    def __init__(
        self,
        spec: PlatformSpec,
        env: Mapping[str, str],
        where: str,
        sid: str,
        *,
        now: float,
        transport: Transport | None = None,
        seat: str = "",
        api_call: Callable[..., dict[str, Any]] | None = None,
    ):
        self.spec, self.env, self.location, self.session_id = spec, env, where, sid
        self.now, self.transport, self.api_call = now, transport, api_call
        self.seat = seat or spec.seat_for({}, env)
        self.path = note_path(env, self.seat, sid)

    # ---- the local note --------------------------------------------------------------------

    def read(self) -> dict[str, Any]:
        """The chat's note, or {}.  A note the seat's retired client wrote is put in this client's shape where it
        lies, the first time it is read (`upgraded_note`), and a chat that client lettered somewhere of its own gets
        its note from there (`adopted_note`)."""
        note = _read_json(self.path)
        if not note and self.spec.retired_note is not None and not os.path.lexists(self.path):
            # No note yet:  the seat's retired client may have lettered this chat, in a place of its own.
            adopted = adopted_note(self.spec, self.env, self.session_id, self.location)
            if adopted is not None:
                _save_json(self.path, adopted)
                return adopted
        fresh = upgraded_note(note, self.spec.platform)
        if fresh is None:
            return note
        # As it was, but for its shape:  `updated_at` stays the old client's.
        _save_json(self.path, fresh)
        return fresh

    def write(self, note: Mapping[str, Any]) -> bool:
        """Save the note; False when it cannot be saved (a state folder that is not writable, or one whose rename
        could not be made durable).  The hook goes on without it, so the letter is still shown, and the next event
        only resumes the registration."""
        tmp = ""
        try:
            folder = os.path.dirname(self.path)
            if _folder_is_link(folder):
                return False
            os.makedirs(folder, mode=0o700, exist_ok=True)
            # An unpredictable name made with O_EXCL:  a symlink planted at a guessable temporary name can never
            # redirect the write to another file.
            fd, tmp = tempfile.mkstemp(dir=folder, prefix=".letter-", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(
                    dict(
                        _safe_note(note),
                        session_id=self.session_id,
                        platform=self.spec.platform,
                        updated_at=self.now,
                    ),
                    fh,
                    sort_keys=True,
                )
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
            tmp = ""  # renamed into place:  nothing is left to clean up
            _sync_folder(folder)
        except (OSError, TypeError, ValueError):
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            return False
        return True

    # ---- the registry ----------------------------------------------------------------------

    def argv(
        self, op: str, title: str = "", parent: str = "", issues: str = "", project: str = ""
    ) -> list[str]:
        """The registry side's command line.  Values that carry words go in the `--name=value` form, so a title that
        starts with a dash is still the title and never an option."""
        argv = [
            op,
            "--platform",
            self.spec.platform,
            "--location",
            self.location,
            "--session-id",
            self.session_id,
            "--seat",
            self.seat,
            "--source",
            self.spec.source,
        ]
        words = clean_title(title)
        if words:
            argv.append("--title=" + words)
        if parent and op == "register":
            try:
                argv.append("--parent-session-id=" + SI.check(parent, "the parent session id"))
            except ValueError:
                pass  # not a session id, so no parent: the chat is picked like a main chat
        if issues and op == "issues":
            argv.append("--issues=" + issues)
        project = clean_project(project)
        if project and op == "register":
            argv.append("--project=" + project)
        return argv

    def registry(
        self,
        op: str,
        title: str = "",
        parent: str = "",
        issues: str = "",
        timeout: int = 0,
        project: str = "",
        end_reason: str = "",
    ) -> dict[str, Any]:
        """One call to the registry side, answered as its JSON.  Whatever goes wrong, on the way or in the registry
        side, is an error answer: a hook never blocks a chat, and never stops on a call that failed."""
        try:
            return self._registry(op, title, parent, issues, timeout, project, end_reason)
        except Exception as exc:  # noqa: BLE001 - the hook never blocks a chat
            return {"error": "the registry call failed (%s)" % type(exc).__name__}

    def _registry(
        self,
        op: str,
        title: str,
        parent: str,
        issues: str = "",
        timeout: int = 0,
        project: str = "",
        end_reason: str = "",
    ) -> dict[str, Any]:
        if not self.location:
            return {"error": NO_LOCATION}
        argv = self.argv(op, title, parent, issues, project)
        if op == "close" and isinstance(self.transport, _RegistrySSH):
            argv.append("--end-reason=" + end_reason)
        if timeout and isinstance(self.transport, _RegistrySSH):
            return _answer(dict(self.transport(argv, ancestor_timeout=timeout)))
        return _registry_side(
            argv,
            self.env,
            self.transport,
            timeout or registry_call_timeout(self.spec),
            api_call=self.api_call,
        )


def _registry_side(
    argv: list[str],
    env: Mapping[str, str],
    transport: Transport | None,
    call_timeout: int = 0,
    *,
    api_call: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The registry side's answer to one command line:  through the test's transport when there is one, else in
    process, where it makes its one API call."""
    if transport is not None:
        return _answer(dict(transport(argv)))
    out = io.StringIO()
    registry_main(argv, env=env, stdout=out, call_timeout=call_timeout, api_call=api_call)
    return _answer(_last_json(out.getvalue()))


class Out:
    """What the hook prints, in the spec's output style.  `hook` is Claude Code's hookSpecificOutput (context and a
    sessionTitle), `text` is the context alone as plain lines, `json` is one object for a plugin to read."""

    def __init__(self, stream: TextIO, spec: PlatformSpec, hook_event: str):
        self.stream, self.spec, self.hook_event = stream, spec, hook_event

    def emit(
        self, event: str, *, context: str = "", title: str | None = None, label: str = ""
    ) -> None:
        if self.hook_event and self.hook_event in self.spec.quiet_events:
            return  # the platform takes no output from this event
        style = self.spec.output
        if style == "hook":
            body: dict[str, str] = {
                "hookEventName": self.hook_event or _HOOK_NAMES.get(event, "SessionStart")
            }
            if context:
                body["additionalContext"] = context
            if title and self.spec.title_in_output:
                body["sessionTitle"] = title
            if len(body) > 1:
                self.stream.write(json.dumps({"hookSpecificOutput": body}) + "\n")
        elif style == "text":
            if context:
                self.stream.write(context + "\n")
        else:
            body = {"event": event, "platform": self.spec.platform}
            if label:
                body["label"] = label
            if context:
                body["context"] = context
            if title:
                body["title"] = title
            if len(body) > 2:
                self.stream.write(json.dumps({"platform_letter": body}, sort_keys=True) + "\n")


def reminder(spec: PlatformSpec, note: Mapping[str, Any]) -> str:
    label = note.get("label") or ""
    gen = note.get("generation") or 1
    ref = "%s %s%s" % (spec.display, label, " (gen %d)" % gen if gen > 1 else "")
    # Rendered copy: a sentence gap is U+00A0 plus a space, and a colon or semicolon takes one space.
    return (
        'Operator session letter: %s, on the %s.  This chat is addressed as "@**%s** %s", and its title '
        'starts with "%s" in English; keep that prefix if the chat is renamed.'
        % (
            ref,
            "AWS" if note.get("location") == "aws" else note.get("location"),
            spec.display,
            label,
            note_prefix(note, label),
        )
    )


def untitled_context(
    body: Mapping[str, Any], env: Mapping[str, str], seat: str, sid: str, display: str, product: str
) -> str:
    """The context line for a platform whose hooks cannot set a chat's title (such as Cursor), from one `json` style
    answer (`{"context", "label"}`):  the chat is told its letter and how it is addressed, and that its title does not
    carry the letter.  Any other line (no letter yet, another seat's) is the library's own, as it is."""
    context = _text(
        body.get("context")
    )  # not `tidy`:  the library's sentence gaps stay as they are
    label = _text(body.get("label"))
    head, mark, _ = context.partition("Operator session letter:")
    if not (label and mark):
        return context
    try:
        with open(note_path(env, seat, sid), encoding="utf-8") as fh:
            note = json.load(fh)
    except (OSError, ValueError):
        note = {}
    note = note if isinstance(note, dict) else {}
    gen = note.get("generation") or 1
    where = {"server": "server", "aws": "AWS"}.get(note.get("location"), "Mac")
    ref = "%s %s%s" % (
        display,
        label,
        " (gen %d)" % gen if isinstance(gen, int) and gen > 1 else "",
    )
    # Rendered copy:  a sentence gap is U+00A0 plus a space.
    return (
        '%sOperator session letter: %s, on the %s.  This chat is addressed as "@**%s** %s".  %s gives a '
        "hook no way to set a chat's title, so the title does not carry the letter; a name the owner gives this chat "
        'should start with "%s".'
        % (head, ref, where, display, label, product, note_prefix(note, label))
    )


def held(note: Mapping[str, Any], *extra: object) -> tuple[str, ...]:
    """The letters this chat holds or held: the one in its note, the ones it held before, and any `extra`."""
    seen: list[str] = []
    for label in (*extra, note.get("label"), *(note.get("labels") or ())):
        if isinstance(label, str) and LABEL_RE.fullmatch(label) and label not in seen:
            seen.append(label)
    return tuple(seen)


def refused(answer: Mapping[str, Any]) -> bool:
    """The assigner answered, and the answer is no letter:  every pair is live, or it holds no registration for the
    chat.  Anything else that carries an error is a call that got no answer (not configured, unreachable, a timeout)."""
    error = str(answer.get("error") or "")
    return error == NO_REGISTRATION or (error.startswith("all ") and error.endswith(REFUSED_TAIL))


def _apply(chat: Chat, answer: Mapping[str, Any], note: dict[str, Any]) -> dict[str, Any]:
    """Fold one register answer into the note: open, failed (no letter, for any reason), or held by another seat.  A
    failed note holds no letter (`label` is ""), and its `failed_at` is the stamp that throttles asking again.

    A chat that holds a letter keeps it when the call merely got no answer (an Eavesdropper redeploy, a timeout):  only
    a refusal takes the letter off.  Its `sync_failed_at` stamp holds the next call back for RETRY_SECONDS."""
    refusal = str(answer.get("title_refused") or "")
    if refusal:
        # A refused title keeps its code and nothing else:  the note says the field and the code, never the words
        # that were in it.
        note = dict(note, title_refused=refusal)
    if ("error" in answer or not answer.get("outcome")) and lettered(note) and not refused(answer):
        return dict(note, location=chat.location, sync_failed_at=chat.now)
    if "error" in answer or not answer.get("outcome"):
        return dict(
            note,
            state="failed",
            label="",
            location=chat.location,
            failed_at=chat.now,
            error=str(answer.get("error") or "no answer")[:200],
        )
    if answer["outcome"] == "seat_mismatch":
        return dict(note, state="mismatch", label="")
    if not answer.get("label"):
        return dict(
            note,
            state="failed",
            label="",
            location=chat.location,
            failed_at=chat.now,
            error="the Operator issued no letter",
        )
    fresh = note.get("label") != answer["label"] or note.get("state") != "open"
    out = dict(
        note,
        state="open",
        label=answer["label"],
        generation=int(answer.get("generation") or 1),
        record_id=answer.get("record_id", ""),
        location=chat.location,
        touched_at=chat.now,
        labels=list(held(note, answer["label"], answer.get("previous")))[:8],
    )
    if fresh:
        out["titled"] = False
        # The name the platform kept over a "??" title while the chat held no letter (`unlettered_seen`) is not a rename
        # the letter's hooks have handled, so it does not outlive the letterless period:  a rename to that very name,
        # later, is still a rename.  (`seen` itself stays:  it also holds the name a chat started with.)
        out.pop("unlettered_seen", None)
    out.pop("error", None)
    out.pop("failed_at", None)
    out.pop("sync_failed_at", None)  # the registry just answered
    out.pop("gone_at", None)  # a chat reported gone that registers again is not gone
    return out


def lettered(note: Mapping[str, Any]) -> bool:
    """The chat holds a letter:  its note is open and names one."""
    return note.get("state") == "open" and bool(note.get("label"))


def _label(note: Mapping[str, Any]) -> str:
    """The letter the note holds, when it is one:  a note that names something else (a broken label) holds
    no letter to put on a title."""
    for label in held(note):
        return label
    return ""


#: The prefix forms a title may carry, matched against its head:  the whole identity has a host code
#: ("AA.4.S: ", AFC-974);  the older forms ("AA: ", "AA.4: ") and the "??" mark do not.
PREFIX_HAS_HOST = re.compile(
    r"^[A-Z]{2}\.[1-9][0-9]*\.(" + "|".join(sorted(HOST_CODES.values())) + r"): $"
)


def prefix_has_host(prefix: str) -> bool:
    """The prefix carries the chat's whole identity, host code included ("AA.4.S: ", AFC-974)."""
    return bool(PREFIX_HAS_HOST.fullmatch(prefix))


def letter_lost(note: Mapping[str, Any], current: object) -> bool:
    """The chat holds a letter and the title on it no longer carries the chat's whole identity.

    A chat's letter lives in its own note and the platform shows the title, so a title that lost the letter (the
    app renamed the chat, or a chat was carried into another one) still belongs to the chat that holds the letter:
    the letter goes back where it was.  A chat with no title at all is in the same case, for the title it wanted
    and never got.

    The no-letter mark ("??: ") is another rule's business:  a chat showing it holds no letter to lose, and the
    repair that gives a chat its first letter owns it.

    A title that carries the letter in an older form without the host code ("AA: ", "AA.4: ") is lost too (owner
    ruling AFC-1009, December 16, 2026):  only the whole identity ("AA.4.S: ") finishes the job, so the restore
    brings an older form up to it even on a chat nobody prompts again — the words under the letter stay as the
    chat carries them.  The generation must be positive (LETTER_FORM's own grammar):  "AA.0.S: " is generation 0,
    no letter form at all, so it is lost like a bare title."""
    if not lettered(note):
        return False
    label = _label(note)
    if not label:
        return False
    line = one_line(current)
    if UNLETTERED_PREFIX.match(line):
        return False
    if not carries_letter(line, (label,)):
        return True
    # The letter is on the title in some form:  it is finished only as the whole identity, host code
    # included ("AA.4.S: ", AFC-974) — an older form ("AA: ", "AA.4: ") is brought up by the restore,
    # on a chat nobody prompts again as much as on a live one (owner ruling AFC-1009, December 16, 2026).
    return not re.match(
        r"^%s\.[1-9][0-9]*\.(%s):( |$)" % (re.escape(label), "|".join(sorted(HOST_CODES.values()))),
        line,
    )


def no_letter(spec: PlatformSpec, note: Mapping[str, Any]) -> str:
    """The context line for a chat that holds no letter, worded by whether the hook can title the chat."""
    mark = (
        'its title starts with "??: "'
        if spec.titles
        else '%s gives a hook no way to set a title, so a name given to this chat should start with "??: "'
        % spec.display
    )
    if note.get("state") == "mismatch":
        return "This chat is registered under another seat, so it takes no letter here and its title is left as it is."
    return (
        "No Operator letter yet (%s), so %s.  A later hook run asks again, at most every ten minutes, and "
        "`simple-chat letter request` asks now." % (note.get("error") or "no answer", mark)
    )


def _join(*parts: str) -> str:
    """Context lines as one context, a sentence gap between them."""
    return "  ".join(part for part in parts if part)


def _thread_link_recorder(chat: Chat) -> Callable[[str], dict[str, Any]]:
    """Keep the parent's registry credentials behind one identity-bound in-process update."""

    def record(link: str) -> dict[str, Any]:
        from . import registry_api

        if not isinstance(link, str):
            return {"code": "thread_link_invalid", "error": "thread_link_invalid"}
        known = tuple(chat.env.get(name, "") for name in _OPERATOR_CHILD_SECRETS)
        if secretscan.scan(link, known):
            return {"code": "thread_link_secret_detected", "error": "thread_link_secret_detected"}
        if isinstance(chat.transport, _RegistrySSH):
            # Registration already supplies the adapter's canonical locator.
            return {}
        if not registry_api.base_url(chat.env):
            return {}
        return registry_api.call(
            chat.env,
            "update",
            {
                "platform": chat.spec.platform,
                "location": chat.location,
                "scope": SCOPE,
                "session_id": chat.session_id,
                "thread_link": link,
            },
            timeout=2,
        )

    return record


def advice(
    chat: Chat, note: dict[str, Any], current: str, data: Mapping[str, Any], reason: str
) -> str:
    """The line the adapter gives the chat's own model about a title the platform will not take from this hook (the
    spec's `title_advice`), or "".

    The adapter is asked on a start and on a prompt, about the title the hook wants on the chat now, because only it
    can tell which chats its platform keeps a title of its own for.  The same line is not given again for
    RETRY_SECONDS (the note's `title_fix_for` and `title_fix_at`), so a start and its first prompt ask once, and a
    chat that never does as it is told is not asked on every prompt;  a line that differs (the letter changed, the
    chat was renamed) goes at once.  An adapter that raises has no advice:  a hook never blocks a chat."""
    advise = chat.spec.title_advice
    if advise is None or note.get("state") not in ("open", "failed"):
        return ""
    label = str(note.get("label") or "") if lettered(note) else ""
    mark = label or UNLETTERED
    want = str(note.get("want") or "")
    prefix = note_prefix(note, label) if label else UNLETTERED + ": "
    title = (
        want if want.startswith(prefix) else compose_note(note, mark, str(note.get("title") or ""))
    )
    request = TitleRequest(
        platform=chat.spec.platform,
        session_id=chat.session_id,
        label=label,
        title=title,
        words=bare(title, (label,)),
        current=current,
        reason=reason,
        data=data,
        env=child_process_env(chat.env),
        record_thread_link=_thread_link_recorder(chat),
        shown=str(note.get("shown") or ""),
        held=held(note),
        prefix=title_prefix(title),
        kept=note_kept(note),
        record_kept=_record_kept(note),
    )
    try:
        text = advise(request)
    except Exception:  # noqa: BLE001 - an adapter's advice never blocks a chat
        return ""
    text = text.strip() if isinstance(text, str) else ""
    if not text:
        return ""
    try:
        asked_at = float(note.get("title_fix_at") or 0)
    except (TypeError, ValueError):
        asked_at = 0.0
    if note.get("title_fix_for") == text and chat.now - asked_at < RETRY_SECONDS:
        return ""
    note.update(title_fix_for=text, title_fix_at=chat.now)
    return text


def unlettered(
    chat: Chat,
    note: dict[str, Any],
    words: str,
    current: str,
    data: Mapping[str, Any],
    reason: str,
    *,
    settable: bool = True,
) -> str | None:
    """Title a chat that holds no letter "??: <words>" (owner, Nov 11, 2026), the way `present` titles any chat, and
    keep the words in the note so the letter that comes later goes on the same words.  `words` never carries a
    letter or the mark:  it is `bare` already, so the mark is never doubled."""
    words = "" if words == PLACEHOLDER else words
    if words:
        note["title"] = words
    note["titled"] = bool(words)
    note["placeholder"] = compose(UNLETTERED, "")
    title = compose(UNLETTERED, words)
    if note.get("want") == title and note.get("pending"):
        _retry_pending(
            chat, note, current, data
        )  # a writer that failed is asked again on its own clock
        return None
    if note.get("shown") == title and current in (
        "",
        title,
        note.get("seen"),
        note.get("unlettered_seen"),
    ):
        # Already on the chat, or already tried over the name the platform still shows (one it keeps over the
        # hook's title):  a steady "??" chat costs no rename on every prompt.
        return None
    shown = present(chat, note, title, current, data, reason, settable=settable)
    if current and current != title and note.get("shown") == title:
        # One try for each name the platform shows, never one for every prompt, as `_renamed` keeps it for a chat
        # that holds a letter.  Its own key:  `seen` is read as "a rename already handled" once the chat has a letter.
        note["unlettered_seen"] = current
    return shown


def ask_again(
    chat: Chat,
    note: dict[str, Any],
    words: str,
    parent: str,
    *,
    project: str = "",
    force: bool = False,
) -> dict[str, Any]:
    """Ask the assigner for a letter for a chat that holds none, unless it asked less than RETRY_SECONDS ago (its
    `failed_at` stamp) and `force` is off.  Answers the note as it is now:  open when a letter came, else failed (with
    a fresh stamp) or as it was (not due).  An open answer is news to the model (`announce`), and the words go under
    the new letter (`titled` is false, so the next title the hook sets is "<letter>: <words>")."""
    if not force and chat.now - float(note.get("failed_at") or 0) < RETRY_SECONDS:
        return note
    # The words a chat carries under its letter are the ones the whole fleet reads, so they are English
    # (owner, Nov 18, 2026) and carry no secret:  a name in another script is never registered and never goes
    # under a letter, and a name with a credential in it is refused with a code the note keeps.  The chat's own
    # name stays in its own script, in the note, for a chat that holds no letter.
    words, refusal = registry_words(words)
    # Stamped before the chain:  a hook killed inside it (a hung assigner) does not repeat it on the next prompt.
    chat.write(dict(note, failed_at=chat.now))
    fresh = _apply(chat, _enroll(chat, words, parent, project), dict(note, parent=parent))
    if lettered(fresh):
        fresh.update(announce=True, placeholder=compose_note(fresh, str(fresh["label"]), ""))
        # The chat holds a letter now, so the topic it carries is English:  the words it asked with, or the
        # English topic it already had, and never a name in another script.  A refused title is not taken
        # back out of the note either:  the chat waits to be named, and the fallback is scanned too.
        fallback, _ = registry_words(str(fresh.get("title") or ""))
        fresh["title"] = "" if refusal else (words or fallback)
        if refusal:
            fresh["title_refused"] = refusal
    return fresh


def _reissued(spec: PlatformSpec, answer: Mapping[str, Any]) -> str:
    """The context line for a reopened chat whose letter changed, or ""."""
    previous, label = str(answer.get("previous") or ""), str(answer.get("label") or "")
    if answer.get("outcome") == "reopened" and previous and previous != label:
        return (
            "This chat's earlier letter %s went to another chat while this one was closed, so the Operator "
            "issued %s.  " % (previous, label)
        )
    return ""


def follow_letter(note: dict[str, Any], answer: Mapping[str, Any]) -> str:
    """Fold the letter a touch or title answer names into an open chat's note.  Returns the letter the chat held
    before when the registry's is a different one, else "".

    The registry can change a live chat's letter in place (a relabel, or a restore that moves records between
    letters), and the touch and title answers are where the hook hears of it.  A different letter is the caller's
    cue to retitle the chat and tell the model.  The same letter under another generation is folded into the note
    without a word to the model (a chat registered by hand can differ from its note by generation alone);  the title
    carries the generation (AFC-974), so the chat's next prompt puts the new one on it (`_renamed`).  An answer with no letter (an error, a retired letter, or a registry from before the touch
    named one) changes nothing.  The letter is followed as given: the registry is the allocator, and a restore can
    hand a chat a letter another chat's note still holds, so nothing here second-guesses it."""
    if "error" in answer or answer.get("retired") or note.get("state") != "open":
        return ""
    label = answer.get("label")
    held_now = str(note.get("label") or "")
    if not isinstance(label, str) or not LABEL_RE.fullmatch(label) or not held_now:
        return ""
    gen = answer.get("generation")
    valid = isinstance(gen, int) and not isinstance(gen, bool) and gen >= 1
    if valid:
        note["generation"] = gen
    rid = answer.get("record_id")
    if isinstance(rid, str) and rid:
        note["record_id"] = rid
    if label == held_now:
        return ""
    note["label"] = label
    if not valid:
        # The old letter's generation says nothing about the new one: it is the first, as `_apply` reads a register
        # answer that names none.
        note["generation"] = 1
    return held_now


def _follow_title(note: dict[str, Any], prior: str, shown: str) -> str:
    """The title for a chat whose letter just moved from `prior` to the note's: the words of `shown` with every letter
    the chat held taken off (the note's title when that leaves none), under the new letter.  The old letter stays
    in the note's history, so a later prompt still reads a title that carries it as this chat's own."""
    label = str(note["label"])
    note["labels"] = list(held(note, label, prior))[:8]
    note["placeholder"] = compose_note(note, label, "")
    words = bare(shown, held(note))
    if not words or words == PLACEHOLDER:
        words = str(note.get("title") or "")
    return compose_note(note, label, "" if words == PLACEHOLDER else words)


def relabeled(prior: str, label: str) -> str:
    """The context line for a chat whose letter the registry changed in place."""
    return "This chat's Operator letter changed from %s to %s; it is addressed as %s now.  " % (
        prior,
        label,
        label,
    )


# ---- the Linear issues a chat works on (AFC-694) ----------------------------------------
#
# At the start of each turn the hook looks at what the turn before touched (the transcript lines
# since its last look, the git branch of the chat's folder, and the Zulip topics it posted to),
# folds the issue ids it finds into the note, and tells the registry when the set of ids changed.
# The registry keeps the list for the wake router (operator_registry.normalize_issues has the rule).
# Nothing here may block or break a prompt: every read is bounded and every failure is silent.

#: The most transcript one turn reads: only its newest lines, so a huge transcript never slows a prompt.
ISSUE_SCAN_BYTES = 256 * 1024
ISSUE_GIT_TIMEOUT = 2
# The topic of a `simple-chat post --topic "..."` command, and the line `simple-chat post` prints.
_TOPIC_FLAG = re.compile(r"--topic(?:=|\s+)(?:\"([^\"\n]*)\"|'([^'\n]*)'|(\S+))")
_POSTED_TOPIC = re.compile("posted id [0-9]+ to #[^\\n]*? › ([^\\n]+)")
# The parts of a transcript line that are a tool's output, not the chat's own words: a file the turn
# read can name dozens of issues it never worked on, so only the topic rules read those parts.
_QUOTED_TYPES = frozenset({"tool_result", "function_call_output", "custom_tool_call_output"})
_QUOTED_KEYS = frozenset({"toolUseResult", "output", "stdout", "stderr", "result"})
_RUNTIME_CONTEXT_TYPES = frozenset({"environment_context", "runtime_context", "world_state"})
_RUNTIME_CONTEXT_ROLES = frozenset({"developer", "system"})
_issue_finders: dict[bool, Any] = {}


def _issue_finder(any_case: bool) -> Any:
    """The rule that finds an issue id in text.  Text writes an id the way Linear does, in capitals;
    a branch name is lower case by convention ("claude/afc-694-slug"), so it is read in either case."""
    if any_case not in _issue_finders:
        from . import operator_registry as OR

        _issue_finders[any_case] = re.compile(
            r"(?<![A-Za-z0-9])((?:%s)-[0-9]{1,7})(?![A-Za-z0-9])" % OR.ISSUE_KEYS_PATTERN,
            re.IGNORECASE if any_case else 0,
        )
    return _issue_finders[any_case]


def issue_ids_in(text: str, *, any_case: bool = False) -> set[str]:
    from . import operator_registry as OR

    return {OR.valid_issue_id(m.group(1)) for m in _issue_finder(any_case).finditer(text)} - {""}


def _agents_environment_bootstrap_tail(value: Mapping[str, Any]) -> str | None:
    """Return the user text after Codex's injected AGENTS/environment bootstrap, if present."""
    kind = value.get("type")
    if value.get("role") == "user":
        content = value.get("content")
    elif kind == "user_message":
        # Codex's event_msg transcript form wraps the same bootstrap in
        # payload.type=user_message and payload.message, without a role field.
        content = value.get("message")
    else:
        return None
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = "\n".join(
            part["text"]
            for part in content
            if isinstance(part, Mapping) and isinstance(part.get("text"), str)
        )
    elif isinstance(content, Mapping) and isinstance(content.get("content"), list):
        text = "\n".join(
            part["text"]
            for part in content["content"]
            if isinstance(part, Mapping) and isinstance(part.get("text"), str)
        )
    elif isinstance(content, Mapping) and isinstance(content.get("content"), str):
        text = content["content"]
    else:
        return None
    recognized = (
        text.lstrip().startswith("# AGENTS.md instructions for ")
        and "<INSTRUCTIONS>" in text
        and "</INSTRUCTIONS>" in text
    )
    if not recognized:
        return None
    instructions_close = text.find("</INSTRUCTIONS>", text.find("<INSTRUCTIONS>"))
    suffix_start = instructions_close + len("</INSTRUCTIONS>")
    suffix = text[suffix_start:]
    environment_prefix = suffix.lstrip()
    if environment_prefix.startswith("<environment_context>"):
        closing_tag = "</environment_context>"
        environment = suffix.find("<environment_context>")
        closing = suffix.find(closing_tag, environment)
        if closing < 0:
            return None
        return suffix[closing + len(closing_tag) :].strip()
    return suffix.strip()


def _topic_issue_ids(text: str) -> set[str]:
    found: set[str] = set()
    for m in _TOPIC_FLAG.finditer(text):
        found |= issue_ids_in(next(g for g in m.groups() if g is not None))
    for m in _POSTED_TOPIC.finditer(text):
        found |= issue_ids_in(m.group(1))
    return found


def _transcript_strings(
    value: Any, own: list[str], quoted: list[str], inside: bool, depth: int = 0
) -> None:
    if depth > 40:
        return
    if isinstance(value, str):
        (quoted if inside else own).append(value)
    elif isinstance(value, Mapping):
        kind = value.get("type")
        role = value.get("role")
        if (isinstance(role, str) and role in _RUNTIME_CONTEXT_ROLES) or (
            isinstance(kind, str) and kind in _RUNTIME_CONTEXT_TYPES
        ):
            return
        hidden = (
            inside
            or (isinstance(kind, str) and kind in _QUOTED_TYPES)
            or value.get("isMeta") is True
        )
        bootstrap_tail = _agents_environment_bootstrap_tail(value)
        if bootstrap_tail is not None:
            if bootstrap_tail:
                (quoted if hidden else own).append(bootstrap_tail)
            return
        for key, item in value.items():
            if key == "world_state":
                continue
            _transcript_strings(item, own, quoted, hidden or key in _QUOTED_KEYS, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _transcript_strings(item, own, quoted, inside, depth + 1)


_NOT_JSON = object()


def parsed_lines(lines: list[str]) -> list[tuple[str, Any]]:
    """Each transcript line with its JSON (or _NOT_JSON), parsed once for every reader of the same lines."""
    out: list[tuple[str, Any]] = []
    for line in lines:
        try:
            out.append((line, json.loads(line)))
        except ValueError:
            out.append((line, _NOT_JSON))
    return out


def issue_ids_in_lines(lines: list[str], parsed: list[tuple[str, Any]] | None = None) -> set[str]:
    """The issue ids a stretch of transcript names: any id in the chat's own words (its prompts, its
    replies, the commands and tool inputs it wrote), and the topic of any Zulip post, even one a tool's
    output shows.  Known runtime context (developer/system envelopes, Codex world state and a recognizable
    AGENTS/environment bootstrap) is excluded.  A line that is not JSON is read as the chat's own words."""
    found: set[str] = set()
    for line, entry in parsed_lines(lines) if parsed is None else parsed:
        if entry is _NOT_JSON:
            found |= issue_ids_in(line) | _topic_issue_ids(line)
            continue
        own: list[str] = []
        quoted: list[str] = []
        _transcript_strings(entry, own, quoted, False)
        for text in own:
            found |= issue_ids_in(text) | _topic_issue_ids(text)
        for text in quoted:
            found |= _topic_issue_ids(text)
    return found


def read_new_lines(path: object, root: str, scan: object) -> tuple[list[str], dict[str, Any]]:
    """The complete lines a transcript gained since `scan` (the {"path", "offset"} the last call
    returned), and the scan to keep for the next call.

    Only a regular file under `root` is read, so a stray path in hook data cannot point anywhere else.
    At most ISSUE_SCAN_BYTES are read: a first scan, and a transcript that shrank or grew by more than
    that, take only its tail, from the first whole line in it.  A line still being written waits for
    the next turn.  Raises OSError or ValueError for anything that cannot be read."""
    if not isinstance(path, str) or not path:
        raise ValueError("no transcript path")
    base = os.path.realpath(root) + os.sep
    real = os.path.realpath(path)
    if not real.startswith(base) or not os.path.isfile(real):
        raise ValueError("the transcript is not under the platform's own folder")
    size = os.path.getsize(real)
    last = scan if isinstance(scan, Mapping) else {}
    offset = last.get("offset") if last.get("path") == real else None
    known = isinstance(offset, int) and not isinstance(offset, bool) and 0 <= offset <= size
    start = offset if known else max(0, size - ISSUE_SCAN_BYTES)
    if size - start > ISSUE_SCAN_BYTES:
        start, known = size - ISSUE_SCAN_BYTES, False
    with open(real, "rb") as fh:
        fh.seek(start)
        blob = fh.read(size - start)
    end = blob.rfind(b"\n")
    if end < 0:
        return [], {"path": real, "offset": start}
    lines = blob[: end + 1].decode("utf-8", errors="replace").splitlines()
    if start > 0 and not known:
        lines = lines[1:]  # the cut landed inside a line, or at the start of one it cannot tell
    return lines, {"path": real, "offset": start + end + 1}


def branch_issue_ids(cwd: object, run: Callable[..., Any] = subprocess.run) -> set[str]:
    """The issue ids in the git branch of `cwd` ("claude/afc-694-slug" names AFC-694), or none.  Only a
    folder that is a git tree answers, and git gets ISSUE_GIT_TIMEOUT seconds and no prompt."""
    if not isinstance(cwd, str) or not cwd or not os.path.isdir(cwd):
        return set()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", ""),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
    }
    try:
        proc = run(
            ["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=ISSUE_GIT_TIMEOUT,
            stdin=subprocess.DEVNULL,
            env=env,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return set()
    if getattr(proc, "returncode", 1) != 0:
        return set()
    branch = str(getattr(proc, "stdout", "") or "").strip()
    return issue_ids_in(branch, any_case=True) if branch and branch != "HEAD" else set()


def origin_project(cwd: object, run: Callable[..., Any] = subprocess.run) -> str:
    """The repo `cwd` works in, named by its own origin remote, or "".

    The name comes from `git remote get-url origin` and nowhere else:  never the folder's
    own name, never a title.  Both remote spellings parse (scp-like `git@host:org/repo.git`
    and URL forms), and only the repo's own name is kept, so a Mac chat groups with the
    Cloud chats of the same repo.  Anything that is not a git tree with an origin, and any
    name clean_project refuses, leaves the chat's project unknown.  Git gets
    ISSUE_GIT_TIMEOUT seconds and no prompt, exactly like branch_issue_ids."""
    if not isinstance(cwd, str) or not cwd or not os.path.isdir(cwd):
        return ""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", ""),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
    }
    try:
        proc = run(
            ["git", "-C", cwd, "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=ISSUE_GIT_TIMEOUT,
            stdin=subprocess.DEVNULL,
            env=env,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    if getattr(proc, "returncode", 1) != 0:
        return ""
    url = str(getattr(proc, "stdout", "") or "").strip()
    if not url:
        return ""
    if "://" in url:
        url = url.split("://", 1)[1]
        url = url.split("/", 1)[-1] if "/" in url else ""
    elif ":" in url:
        url = url.split(":", 1)[1]  # scp-like: git@host:org/repo.git
    name = url.rstrip("/").rsplit("/", 1)[-1]
    name = name.removesuffix(".git")
    return clean_project(name)


#: The most Zulip topics a note keeps for its chat (the newest), and the longest topic it keeps (Zulip's own limit).
TOPIC_KEEP = 20
TOPIC_CHARS = 60
# The hosted Zulip tools a chat posts with (`zulip_post`, `zulip_reply`, under any MCP server prefix).
_POST_TOOLS = re.compile(r"(?:^|__)zulip_(?:post|reply)$")
# The programs and verbs that post, the flags they take before the verb with a value, and the line `simple-chat post`
# prints for each post it made (cli.py `cmd_post`), read only from the output of that same command.
_POST_PROGRAMS = frozenset({"simple-chat", "agent-sync"})
_POST_VERBS = frozenset({"post", "reply"})
_GLOBAL_VALUE_FLAGS = frozenset({"--as", "--default-seat", "--rc", "--session"})
_POSTED_LINE = re.compile("^posted id [0-9]+ to #[^\\n]*? › ([^\\n]+)$", re.MULTILINE)
_SHELL_PUNCTUATION = ";&|()\n"
# The words that may stand before the program in the command that runs it:  a wrapper (and its flags and their
# values) or a shell keyword.  `echo simple-chat post ...` only names the program, so it is not a post.
_PREFIX_WORDS = frozenset(
    {
        "sudo",
        "env",
        "command",
        "nohup",
        "time",
        "exec",
        "timeout",
        "nice",
        "ionice",
        "stdbuf",
        "then",
        "do",
        "else",
        "if",
        "while",
        "!",
    }
)
_ASSIGNMENT = re.compile("^[A-Za-z_][A-Za-z0-9_]*=")
_DURATION = re.compile("^[0-9]+(?:[.][0-9]+)?[smhd]?$")  # `timeout 10 simple-chat ...`


def _clean_topic(text: object) -> str:
    if not isinstance(text, str):
        return ""
    return " ".join(text.split())[:TOPIC_CHARS].strip()


def _runs_program(before: list[str]) -> bool:
    """True when the words before a program name only wrap it (`sudo`, `env A=b`, a shell keyword), so it is run."""
    for i, word in enumerate(before):
        if (
            os.path.basename(word) in _PREFIX_WORDS
            or _ASSIGNMENT.match(word)
            or word.startswith("-")
            or _DURATION.match(word)
        ):
            continue
        if i > 0 and before[i - 1].startswith("-") and "=" not in before[i - 1]:
            continue  # the value of a wrapper's flag, such as `sudo -u jay`
        return False
    return True


def _shell_tokens(command: str, posix: bool) -> list[str]:
    lexer = shlex.shlex(command, posix=posix, punctuation_chars=_SHELL_PUNCTUATION)
    lexer.whitespace = " \t\r"  # a newline ends a command, as `;` does
    lexer.whitespace_split = True
    return list(lexer)


def _command_posts(command: object) -> list[str] | None:
    """The literal `--topic` of each `simple-chat` (or `agent-sync`) `post` or `reply` in one shell command, or None
    when the command posts nothing.  A topic that is not literal (a `$VAR`) is kept as "" so the printed line can
    name it.  `read --topic`, another program's `--topic` and a command that does not parse are not posts."""
    if not isinstance(command, str):
        return None
    try:
        tokens = _shell_tokens(command, True)
        raw_tokens = _shell_tokens(command, False)  # the same words with their quotes kept
    except ValueError:
        return None
    if len(raw_tokens) != len(tokens):
        raw_tokens = [""] * len(
            tokens
        )  # no quoting to go by:  a `$` topic then needs the printed line
    segments: list[list[str]] = [[]]
    raw_segments: list[list[str]] = [[]]
    for token, raw in zip(tokens, raw_tokens):
        if token and all(ch in _SHELL_PUNCTUATION for ch in token):
            segments.append([])
            raw_segments.append([])
        else:
            segments[-1].append(token)
            raw_segments[-1].append(raw)
    posts: list[str] = []
    for words, raws in zip(segments, raw_segments):
        for at, word in enumerate(words):
            if os.path.basename(word) not in _POST_PROGRAMS or not _runs_program(words[:at]):
                continue
            rest = words[at + 1 :]
            i = 0
            while i < len(rest) and rest[i].startswith("-"):
                i += 2 if rest[i] in _GLOBAL_VALUE_FLAGS else 1
            if i >= len(rest) or rest[i] not in _POST_VERBS:
                break
            topic = ""
            args = rest[i + 1 :]
            raw_args = raws[at + 1 :][i + 1 :]
            raw_topic = ""
            for j, arg in enumerate(args):
                if arg == "--topic" and j + 1 < len(args):
                    topic, raw_topic = args[j + 1], raw_args[j + 1]
                elif arg.startswith("--topic="):
                    topic, raw_topic = arg[len("--topic=") :], raw_args[j][len("--topic=") :]
            # A shell variable or a substitution is not the topic the command posted to:  only the printed line says
            # that.  (A hosted call's topic and a printed line's never went through a shell, so `$` is just text.)
            # A topic in single quotes is literal, so it is kept:  judged from this argument's own quoting.
            expands = any(mark in topic for mark in ("$", "`")) and raw_topic != f"'{topic}'"
            posts.append("" if expands else _clean_topic(topic))
            break
    return posts or None


def _result_text(value: Any, depth: int = 0) -> str:
    """The text of a tool result's content (a string, or a list of text parts)."""
    if depth > 8:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(_result_text(item, depth + 1) for item in value)
    if isinstance(value, Mapping):
        return _result_text(
            value.get("text") if "text" in value else value.get("content"), depth + 1
        )
    return ""


def _walk_topics(
    value: Any, pending: dict[str, tuple[str, list[str]]], found: list[str], depth: int = 0
) -> None:
    """One transcript entry's part in the topic count:  a post call (a Bash `simple-chat post` or `reply`, or a hosted
    `zulip_post` or `zulip_reply`) waits in `pending` under its tool_use id, and counts only when its own tool_result
    comes back without an error."""
    if depth > 40:
        return
    if isinstance(value, list):
        for item in value:
            _walk_topics(item, pending, found, depth + 1)
        return
    if not isinstance(value, Mapping):
        return
    kind = value.get("type")
    if kind == "tool_use":
        call_id, name, args = value.get("id"), value.get("name"), value.get("input")
        if not (
            isinstance(call_id, str)
            and call_id
            and isinstance(name, str)
            and isinstance(args, Mapping)
        ):
            return
        if _POST_TOOLS.search(name):
            pending[call_id] = ("hosted", [_clean_topic(args.get("topic"))])
        else:
            posts = _command_posts(args.get("command"))
            if posts is not None:
                pending[call_id] = ("command", posts)
        return
    if kind == "tool_result":
        call = (
            pending.pop(value.get("tool_use_id"), None)
            if isinstance(value.get("tool_use_id"), str)
            else None
        )
        if call is None or value.get("is_error") is True:
            return
        how, topics = call
        if how == "command":
            printed = [
                m.group(1) for m in _POSTED_LINE.finditer(_result_text(value.get("content")))
            ]
            topics = [_clean_topic(t) for t in printed] if printed else topics
        found.extend(topics)
        return
    for item in value.values():
        if isinstance(item, (list, Mapping)):
            _walk_topics(item, pending, found, depth + 1)


def topics_in_lines(lines: list[str], parsed: list[tuple[str, Any]] | None = None) -> list[str]:
    """The Zulip topics a stretch of a Claude Code transcript posted to, in the order the posts came back, each once:
    a Bash `simple-chat post` or `reply` command the chat ran (the topic its printed `posted id N to #channel › topic`
    line names, else its literal `--topic`), and a hosted `zulip_post` or `zulip_reply` call.  Either counts only when
    its own tool result comes back without an error.  Nothing else is a post:  not a `--topic` in a prompt, a reply or
    another command (`simple-chat read --topic`), and not a `posted id` line in some other tool's output (a log the
    turn read).  A call whose result is not in these lines is not counted.  Other platforms' transcripts give none."""
    found: list[str] = []
    pending: dict[str, tuple[str, list[str]]] = {}
    for _, entry in parsed_lines(lines) if parsed is None else parsed:
        if entry is not _NOT_JSON:
            _walk_topics(entry, pending, found)
    seen: set[str] = set()
    out: list[str] = []
    for topic in found:
        if topic and topic not in seen:
            seen.add(topic)
            out.append(topic)
    return out


def merge_topics(old: object, seen: list[str], now: float) -> list[dict[str, Any]]:
    """The note's `topics` list with `seen` folded in:  each topic once, stamped with the last time a turn posted to
    it, newest last, at most TOPIC_KEEP."""
    kept: dict[str, float] = {}
    for item in old if isinstance(old, list) else []:
        if isinstance(item, Mapping):
            topic = _clean_topic(item.get("topic"))
            at = item.get("at")
            if topic and isinstance(at, (int, float)) and not isinstance(at, bool):
                kept.pop(topic, None)
                kept[topic] = float(at)
    for topic in (_clean_topic(item) for item in seen):
        if topic:
            kept.pop(topic, None)
            kept[topic] = now
    ordered = sorted(kept.items(), key=lambda kv: kv[1])[-TOPIC_KEEP:]
    return [{"topic": topic, "at": at} for topic, at in ordered]


def collect_issue_ids(
    note: dict[str, Any],
    data: Mapping[str, Any],
    root: str,
    run: Callable[..., Any] = subprocess.run,
    now: float | None = None,
) -> set[str]:
    """The ids this turn finds, from the hook data's `transcript_path` (only the lines since the scan
    point the note keeps) and `cwd` (its branch).  A source that fails gives nothing.  Given `now`, the
    Zulip topics those lines posted to are folded into the note's `topics` as well (AFC-702)."""
    found: set[str] = set()
    path = data.get("transcript_path")
    if isinstance(path, str) and path:
        try:
            lines, note["issues_scan"] = read_new_lines(path, root, note.get("issues_scan"))
            parsed = parsed_lines(lines)  # one parse for both readers
            found |= issue_ids_in_lines(lines, parsed)
            if now is not None:
                topics = topics_in_lines(lines, parsed)
                if topics:
                    note["topics"] = merge_topics(note.get("topics"), topics, now)
        except (OSError, ValueError, TypeError):
            pass
    try:
        found |= branch_issue_ids(data.get("cwd"), run)
    except Exception:  # noqa: BLE001 - a hook never stops for this
        pass
    return found


def sync_issues(
    note: dict[str, Any],
    data: Mapping[str, Any],
    root: str,
    now: float,
    send: Callable[[str], Mapping[str, Any]],
    *,
    run: Callable[..., Any] = subprocess.run,
) -> None:
    """Fold this turn's ids into the note's `issues`, and tell the registry when the set of ids changed.

    `send` takes the whole list as JSON (the registry's update replaces what it holds) and answers with
    the registry's answer.  It is called only when the set of ids differs from the one the registry
    last took (`issues_sent`), and not again for RETRY_SECONDS after a call that failed, so a registry
    that is down, or too old to know the field, costs one call per wait.  A hook with neither a
    transcript nor a folder in its data finds nothing and sends nothing.  Nothing here raises."""
    try:
        from . import operator_registry as OR

        seen = collect_issue_ids(note, data, root, run, now)
        old = note.get("issues")
        issues = OR.merge_issues(old, seen, now) if seen else OR.normalize_issues(old or [])
        if issues:
            note["issues"] = issues
        wanted = sorted(OR.issue_ids(issues))
        if not wanted or wanted == sorted(note.get("issues_sent") or []):
            return
        if now - float(note.get("issues_failed_at") or 0) < RETRY_SECONDS:
            return
        answer = send(json.dumps(issues, separators=(",", ":")))
        if not isinstance(answer, Mapping) or "error" in answer or answer.get("retired"):
            note["issues_failed_at"] = now
            return
        taken = answer.get("issues")
        note["issues_sent"] = sorted(OR.issue_ids(taken)) if isinstance(taken, list) else wanted
        note.pop("issues_failed_at", None)
    except Exception:  # noqa: BLE001 - a hook never stops for this
        return


def end_of_turn(
    note: dict[str, Any],
    data: Mapping[str, Any],
    root: str,
    now: float,
    send: Callable[[str], Mapping[str, Any]],
    *,
    run: Callable[..., Any] = subprocess.run,
) -> None:
    """The end-of-turn report a platform's turn-end hook calls (AFC-702):  the Linear issues and Zulip topics the turn
    that just ended touched, so the last turn of a chat is recorded without waiting for a next prompt.

    It is the same scan the prompt hook runs (`sync_issues`), from the same scan point, so a turn is read once:  the
    prompt hook stays the fallback for a turn whose end hook never ran (a platform with no turn-end event, a hook that
    timed out), and finds nothing new after one that did.  The issues reach the registry;  the topics stay in the
    chat's own note until the registry has a field for them.  Only an open chat with a letter reports.  Nothing here
    raises, and a registry that does not answer costs at most one call per RETRY_SECONDS."""
    if note.get("state") != "open" or not note.get("label"):
        return
    sync_issues(note, data, root, now, send, run=run)


#: The note keys the end-of-turn report owns.  Only these go back into the note after the registry call.
TURN_KEYS = ("issues", "issues_scan", "issues_sent", "issues_failed_at", "topics")


def turn_note(
    before: Mapping[str, Any], after: Mapping[str, Any], fresh: Mapping[str, Any]
) -> dict[str, Any] | None:
    """The note to save after an end-of-turn report:  the note as it is on disk now (`fresh`, read again after the
    registry call, which can take seconds), with only TURN_KEYS taken from the report's copy (`after`;  a key the
    report removed from `before` is removed).  So a SessionEnd or a prompt hook that wrote the note meanwhile (a
    close, a new title) is never undone by a stale copy.  None when the note is gone:  nothing is saved."""
    if not fresh:
        return None
    out = dict(fresh)
    for key in TURN_KEYS:
        if key in after:
            out[key] = after[key]
        elif key in before:
            out.pop(key, None)
    return out


def enroll_children(chat: Chat, started: float | None = None) -> int:
    """Register the sub-thread children of this chat that hold no letter, on the chat's own turn end
    (`on_turn`):  a platform that runs no hook inside a sub-agent (ZCode) would otherwise leave every child
    unlettered, so the parent - whose turn end already runs - enrolls its own.  The replay is the child's own
    start (`on_start`, the repair pass's replay), so the child takes the pair after its parent's in the
    parent's row, its parent already settled costs no call of its own, and its title is written as any
    chat's start would write it.

    A parent that holds no letter enrolls nothing:  a child's pair comes from its parent's row, and a parent
    with none is its own flow's to fix (its next prompt or turn end asks again, and the turn end after that
    enrolls the children).  A child that holds a letter costs one note read;  one that was refused or failed
    is not asked again until RETRY_SECONDS have passed (its note's `failed_at` - a parent row that is full is
    refused, logged in the child's own note, and never retried in a storm);  and a pass replays at most
    CHILD_ENROLL_MAX children, starting no new replay once CHILD_ENROLL_SECONDS have gone by since the
    turn-end pass began - `on_turn` passes its own start, so the gate covers the parent's turn work too,
    not just the enrollment tail.  Whatever one child's replay breaks never reaches the parent's chat:
    each child is its own try (naming it, reading its note, checking its retry window and replaying its
    start all sit inside one guarded region), and this whole pass is the hook's quiet side work.
    Returns the children whose starts were replayed."""
    spec = chat.spec
    if spec.child_sessions is None or spec.chat_payload is None:
        return 0
    if not lettered(chat.read()):
        return 0  # a child's pair comes from its parent's row; a parent with no letter has none to give
    try:
        listed = list(spec.child_sessions(chat.env, chat.session_id) or [])
    except Exception:  # noqa: BLE001 - the store an adapter reads is never the chat's own business
        return 0
    home = str(chat.env.get("HOME") or os.path.expanduser("~"))
    deadline = (time.monotonic() if started is None else started) + CHILD_ENROLL_SECONDS
    replayed = 0
    for item in listed:
        if replayed >= CHILD_ENROLL_MAX or time.monotonic() >= deadline:
            break  # the rest wait for the next turn end:  no child's start may stretch this one
        try:
            sid = SI.check(_text(item), "a listed child session id")
            payload = dict(spec.chat_payload(sid))
            if _text(spec.kind(payload, chat.env)) != "subagent" or not in_scope(
                spec, chat.env, payload
            ):
                continue  # the store no longer calls it this chat's sub-thread child
            child = Chat(
                spec,
                chat.env,
                chat.location,
                sid,
                now=chat.now,
                transport=chat.transport,
                seat=chat.seat,
            )
            note = child.read()  # inside the guard:  one unreadable note is one child not enrolled
            if note.get("state") in ("closed", "mismatch") or lettered(note):
                continue
            if chat.now - _seconds(note.get("failed_at")) < RETRY_SECONDS:
                continue  # a refusal or a failed ask is not repeated on every turn end
            on_start(child, payload, Out(io.StringIO(), spec, ""), home)
        except Exception:  # noqa: BLE001 - one child's enrollment never stops the pass, or the chat
            continue
        replayed += 1
    return replayed


def on_turn(chat: Chat, data: Mapping[str, Any]) -> int:
    """A turn ended (a spec that maps its turn-end event to `turn`):  ask again for a missing letter, report the turn,
    print nothing, close nothing.

    A letter that comes here goes on the title through the adapter's writer when it has one;  a platform that takes
    titles only from hook output gets it at the next prompt, which reads `titled` false and `announce` true.  For a
    lettered chat on a platform whose writer renames natively, the turn end also does the rename part (a platform
    that retitled the chat itself, dropping the letter, gets it back)."""
    started = (
        time.monotonic()
    )  # the enrollment tail shares this pass's whole budget, not a fresh one
    note = chat.read()
    if not note:
        return 0
    if lettered(note) and chat.spec.title_writer is not None:
        on_rename(chat, data, Out(io.StringIO(), chat.spec, ""))
        note = chat.read()
        if note.get("pending"):
            current = chat_name(chat.spec.current_title(data, chat.env))
            before_pending = (
                note.get("pending"),
                note.get("shown"),
                note.get("retry_at"),
                note.get("turn_retried"),
            )
            _retry_pending(chat, note, current, data, force=not note.get("turn_retried"))
            if (
                note.get("pending"),
                note.get("shown"),
                note.get("retry_at"),
                note.get("turn_retried"),
            ) != before_pending:
                chat.write(note)
    elif not lettered(note) and note.get("state") not in ("mismatch", "closed"):
        parent = parent_of(chat, note, data)
        note = ask_again(
            chat,
            note,
            str(note.get("title") or ""),
            parent,
            project=origin_project(data.get("cwd")),
        )
        if lettered(note) and note.get("announce"):
            current = chat_name(chat.spec.current_title(data, chat.env))
            title = compose_note(note, str(note["label"]), str(note.get("title") or ""))
            present(chat, note, title, current, data, "retry", settable=False)
            note["titled"] = note.get("shown") == title
        chat.write(note)
    before = copy.deepcopy(note)
    end_of_turn(
        note,
        data,
        _text(chat.env.get("HOME")) or os.path.expanduser("~"),
        chat.now,
        lambda text: chat.registry("issues", issues=text),
    )
    merged = turn_note(before, note, chat.read())
    if merged is not None:
        chat.write(merged)
    enroll_children(chat, started)
    return 0


def _issues_answer(out: Mapping[str, Any]) -> dict[str, Any]:
    """The registry side's answer to an `issues` call, from the registry's update answer."""
    if out.get("outcome") == "closed":
        return {"retired": True, "record_id": out.get("record_id", "")}
    return {
        "ok": True,
        "record_id": out.get("record_id", ""),
        "issues": list(out.get("issues") or []),
    }


def _issues_value(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text  # refused by the registry as any value that is not a list is


def record_issues_api(
    env: Mapping[str, str], identity: Mapping[str, Any], text: str, timeout: int = 0
) -> dict[str, Any]:
    """The `issues` op through the registry API: its update, with the list it carries."""
    out = _call_api(env, "update", {**identity, "issues": _issues_value(text)}, timeout=timeout)
    error = _api_error(out)
    if error is not None:
        return error
    return _issues_answer(out)


def _write_title(
    chat: Chat,
    note: dict[str, Any],
    title: str,
    current: str,
    data: Mapping[str, Any],
    reason: str,
) -> bool:
    """Ask the adapter's writer to put `title` on the chat.  A writer that raises has failed, and a hook never
    blocks a chat, so the exception is swallowed.

    The note keeps what the writer left (`kept`):  a writer that keeps a person's name says so through the request
    (`record_kept`), and a write that succeeded leaves the hook's title on the chat, so the note says that.  A
    failed write says nothing, because the chat still carries whatever it carried."""
    writer = chat.spec.title_writer
    if writer is None:
        return False
    label = str(note.get("label") or "")
    kept_here = False

    def record_kept(kept: bool) -> None:
        nonlocal kept_here
        kept_here = True
        note["kept"] = bool(kept)

    request = TitleRequest(
        platform=chat.spec.platform,
        session_id=chat.session_id,
        label=label,
        title=title,
        words=bare(title, (label,)),
        current=current,
        reason=reason,
        data=data,
        env=child_process_env(chat.env),
        record_thread_link=_thread_link_recorder(chat),
        shown=str(note.get("shown") or ""),
        held=held(note),
        prefix=title_prefix(title),
        kept=note_kept(note),
        record_kept=record_kept,
    )
    try:
        wrote = bool(writer(request))
    except Exception:  # noqa: BLE001 - a title writer never blocks a chat
        return False
    if wrote and not kept_here:
        note["kept"] = False
    return wrote


def present(
    chat: Chat,
    note: dict[str, Any],
    title: str,
    current: str,
    data: Mapping[str, Any],
    reason: str,
    *,
    settable: bool = True,
) -> str | None:
    """Put `title` on the chat: through the adapter's writer when it has one, else in the hook's own output.  Returns
    the title the hook should print, or None.  A writer that fails with no output route leaves the title pending, and
    a later prompt tries again, no sooner than RETRY_SECONDS after the failure."""
    spec = chat.spec
    note["want"] = title
    if title == current:
        note.update(shown=title, pending=False)
        note.pop("retry_at", None)
        note.pop("turn_retried", None)
        return None
    wrote = _write_title(chat, note, title, current, data, reason)
    if wrote:
        note.update(shown=title, pending=False)
        note.pop("retry_at", None)
        note.pop("turn_retried", None)
        return None
    if spec.title_in_output and settable:
        note.update(shown=title, pending=False)
        note.pop("retry_at", None)
        note.pop("turn_retried", None)
        return title
    note["pending"] = spec.title_writer is not None
    if note["pending"]:
        note["retry_at"] = (
            chat.now + RETRY_SECONDS
        )  # a writer that is down is not asked again on every prompt
        note.pop("turn_retried", None)
    return None


def _retry_pending(
    chat: Chat,
    note: dict[str, Any],
    current: str,
    data: Mapping[str, Any],
    *,
    force: bool = False,
) -> None:
    want = str(note.get("want") or "")
    if not (note.get("pending") and want and chat.spec.title_writer is not None):
        return
    if want == current:
        note.update(shown=want, pending=False)
        note.pop("retry_at", None)
        note.pop("turn_retried", None)
        return
    if not force and chat.now < _seconds(note.get("retry_at")):
        return
    if _write_title(chat, note, want, current, data, "retry"):
        note.update(shown=want, pending=False)
        note.pop("retry_at", None)
        note.pop("turn_retried", None)
    else:
        note["retry_at"] = chat.now + RETRY_SECONDS
        if force:
            note["turn_retried"] = True


def _gone(answer: Mapping[str, Any]) -> bool:
    """The Operator has no live registration for this chat: its letter was retired, or the registry was restored from
    an older copy.  Either way the hook registers again."""
    return bool(answer.get("retired")) or answer.get("error") == NO_REGISTRATION


def _failed(answer: Mapping[str, Any]) -> bool:
    """The call did not reach a registry that answered (an asleep Mac, a refused request): try it again later."""
    return "error" in answer and not _gone(answer)


def _push(chat: Chat, note: dict[str, Any], op: str, words: str = "") -> dict[str, Any]:
    """Tell the Operator a chat's words (`title`) or that it is still here (`touch`).  An answer that is an error is not
    a delivery: the words stay in the note as `unsent`, and nothing more is sent until RETRY_SECONDS have passed, so a
    Mac that is asleep costs one hop every ten minutes, not one on every prompt.  Returns the registry's answer, or {}
    when the call was held back."""
    if op == "title" and words:
        words, refusal = registry_words(words)
        if refusal:
            # A name with a credential in it is never sent:  the note keeps the code, never the value.
            note["title_refused"] = refusal
            return {}
        note["unsent"] = words
    if chat.now - float(note.get("sync_failed_at") or 0) < RETRY_SECONDS:
        return {}
    answer = chat.registry(op, title=words)
    if _failed(answer):
        note["sync_failed_at"] = chat.now
        return answer
    note.pop("sync_failed_at", None)
    if not _gone(answer):
        note["touched_at"] = chat.now
        if op == "title":
            note.pop("unsent", None)
    return answer


def parent_of(chat: Chat, note: dict[str, Any], data: Mapping[str, Any]) -> str:
    """The session id of the chat that started this one, or "".

    A parent the note knows is not asked for again:  a chat's parent never changes.  A lookup that found none is
    not repeated for RETRY_SECONDS (the note's `parent_asked_at`), because an adapter's lookup can cost a call to
    another host, and a chat with no letter would otherwise make it on every prompt.  An adapter that raises has
    found no parent."""
    known = str(note.get("parent") or "")
    asked = note.get("parent_asked_at")
    if known or (asked is not None and 0 <= chat.now - _seconds(asked) < RETRY_SECONDS):
        return known
    note["parent_asked_at"] = chat.now
    try:
        found = _text(chat.spec.parent_id(data, chat.env))
    except Exception:  # noqa: BLE001 - a parent is a hint the chat was never owed
        return ""
    if found:
        # Kept at once:  the registration that uses it may wait for its own window.
        note["parent"] = found
    return found


def _settled(note: Mapping[str, Any]) -> bool:
    """The note needs no registration made for it: the chat holds a letter, or another seat holds the chat."""
    return note.get("state") == "mismatch" or (
        note.get("state") == "open" and bool(note.get("label"))
    )


def walk_allowance(spec: PlatformSpec) -> float:
    """The seconds the ancestor walk may spend on one hook:  the row's own hook budget less the
    chat's own chain, which is reserved for it.

    A call count alone cannot say whether a walk fits:  an ancestor's registration chains up to three
    calls (register, reopen, update), and how long each takes is not a number the code knows.  What
    the hook's deadline is spent on is the time the calls really take, so the walk carries the
    seconds it may still spend, every ancestor's call is capped by what is left of them, and the walk
    stops when they are spent:  a slow registry can cost a parent its registration, never the chat's
    own letter."""
    budget = spec.hook_budget or SHARED_HOOK_BUDGET
    chain = REGISTER_CALLS * registry_call_timeout(spec)
    return max(0.0, float(budget - chain))


def _ensure_parent(chat: Chat, parent: str, depth: int = 0, allowance: float = 0.0) -> float:
    """Register a sub-thread's parent before the sub-thread, when the parent holds no live registration.

    The registry gives a sub-thread the pair after its parent's only when it knows the parent; a parent it has never
    seen (its own registration failed, or was swept) counts as no parent, and the sub-thread would take a main pair
    ahead of it.  The parent's note says what the hook last got: open is left alone and costs no hop, anything else
    (no note, failed, closed) is registered now, with the parent's own parent first.  The parent's title and the
    model's reminder wait for its next prompt (`titled` is false and `announce` true).  A spec without `chat_payload`
    does nothing here, and nothing here ever stops the sub-thread's own registration.

    The walk may spend `allowance` seconds and no more (see `walk_allowance`):  each call of an
    ancestor's chain gets a share of what is left of them, so the chain (the register, the reopen
    that may follow it, the title update) cannot outlast the allowance, and the walk stops when it
    is spent.  It returns the seconds it spent, so the generation above it knows what is left."""
    spec = chat.spec
    if spec.chat_payload is None or not parent or depth >= PARENT_DEPTH or allowance <= 0:
        return 0.0
    frame_started = time.monotonic()
    try:
        sid = SI.check(parent, "the parent session id")
        mother = Chat(
            spec,
            chat.env,
            chat.location,
            sid,
            now=chat.now,
            transport=chat.transport,
            seat=chat.seat,
        )
        note = mother.read()
        if _settled(note):
            return
        payload = spec.chat_payload(sid)
        if _text(spec.kind(payload, chat.env)) not in ("chat", "subagent"):
            return 0.0
        grand = _text(spec.parent_id(payload, chat.env)) or str(note.get("parent") or "")
        spent = _ensure_parent(mother, grand, depth + 1, allowance)
        note = (
            mother.read()
        )  # the grandparents' turn may have registered this one (a store that names a loop)
        if _settled(note):
            return spent
        left = allowance - spent
        if left < REGISTER_CALLS:
            return spent  # less than an ancestor's chain is left:  the chat's own registration is what is left
        # The chain is the register, the reopen that may follow it, and the title update, so each of
        # its calls gets a share of what is left and the chain cannot outlast the allowance.  A row
        # that declares no deadline of its own gets the shared one, not a one-second clamp.
        cap = spec.parent_call_timeout or registry_call_timeout(spec)
        mother.write(dict(note, failed_at=chat.now))
        started = time.monotonic()
        words, refusal = registry_words(str(note.get("title") or ""))
        answer = mother.registry(
            "register",
            title=words,
            parent=grand,
            timeout=max(1, min(cap, int(left) // REGISTER_CALLS)),
        )
        if refusal:
            answer["title_refused"] = refusal
        done = _apply(mother, answer, dict(note, parent=grand))
        spent += time.monotonic() - started
        if done["state"] == "open":
            done["announce"] = True
        mother.write(done)
        return spent
    except Exception:  # noqa: BLE001 - the sub-thread is registered whether or not its parent could be
        # The seconds this frame spent are gone with it, so the caller must not be told the budget
        # is untouched:  a failing call that took its time is charged to the walk.
        return time.monotonic() - frame_started


def _enroll(chat: Chat, title: str, parent: str, project: str = "") -> dict[str, Any]:
    """The registry's answer to registering this chat, after its parent has been (see `_ensure_parent`).

    The registry is the sheet the whole fleet reads, so the words it holds are English (owner, Nov 18, 2026):
    a name in another script is never registered, whichever path asks for the letter."""
    _ensure_parent(chat, parent, 0, walk_allowance(chat.spec))
    words, refusal = registry_words(title)
    answer = chat.registry("register", title=words, parent=parent, project=project)
    if refusal:
        answer["title_refused"] = refusal
    return answer


def on_start(chat: Chat, data: Mapping[str, Any], out: Out, home: str) -> int:
    spec = chat.spec
    source = _text(data.get("source")) or "startup"
    current = chat_name(spec.current_title(data, chat.env))
    note = chat.read()
    if note.get("title_pending"):
        # A retired chat whose note still owes a title write (the mark the old retire path left):  the letter is
        # released and the title keeps it (AFC-1018).  The chat is here now, so the mark is cleared before anything
        # else:  a sweep settles every note that carries one.
        note = _retire(chat, note, chat.now)
        chat.write(note)
    if source == "compact":
        if note.get("state") == "open" and note.get("label"):
            parked, parked_ids = peek_wakes(chat, data)
            out.emit(
                "start",
                context=_join(reminder(spec, note), parked),
                label=str(note["label"]),
            )
            consume_wakes(chat, parked_ids)
        return 0
    # /clear starts a new chat that can carry the old chat's name; that name is not this chat's title.
    cleared = source == "clear"
    # A fork, branch or copy carries the other chat's title, and with it the other chat's letter: its words are this
    # chat's to keep, its letter is not.
    carried = source in CARRIED_SOURCES
    named = "" if cleared else bare(current)
    inherited = current if (cleared or carried) else ""
    if named == PLACEHOLDER:
        named = ""  # "<letter>: New Chat" holds the place of a title; it is not one
    loose = named
    if not loose and source in ("resume", "fork"):
        loose = clean_title(spec.stored_title(data, chat.env))
    # The words a chat carries under its letter are the ones the whole fleet reads, so they are English;  the
    # chat's own name stays in whatever script its owner wrote it in.
    words = lettered_topic(loose)
    parent = parent_of(chat, note, data)
    # The repo the chat works in, from its own working directory's origin remote:  the register and the
    # resume/reopen update carry it, so a Mac-local chat groups under its repo like a Cloud chat does.
    answer = _enroll(chat, words, parent, origin_project(data.get("cwd")))
    start = dict(note, inherited=inherited, title=words or note.get("title", ""), parent=parent)
    if inherited:
        start["seen"] = inherited  # the name the chat started with is not a rename
    note = _apply(chat, answer, start)
    if note["state"] == "mismatch":
        # Another seat holds this chat:  the note says so, and its title is that seat's to keep.
        chat.write(note)
        out.emit("start", context=no_letter(spec, note))
        return 0
    if note["state"] == "failed":
        # No letter, for whatever reason:  the chat is titled "??: <Title>" and carries on.
        shown = unlettered(
            chat, note, loose, current, data, "start", settable=source in spec.title_sources
        )
        fix = advice(chat, note, current, data, "start")
        chat.write(note)
        out.emit("start", context=_join(no_letter(spec, note), fix), title=shown)
        return 0
    label = note["label"]
    text = words
    if named:
        # With the letters this chat holds in hand, only those come off its title: an acronym stays.  A carried
        # title is the other chat's, and its letter is not one this chat holds, so the letter-shaped prefix goes.
        text = named if carried else bare(current, held(note, answer.get("previous")))
        if text == PLACEHOLDER:
            text = ""
        text = lettered_topic(text)
        note["title"] = text
        if text != words:
            _push(chat, note, "title", text)
    placeholder = compose_note(note, label, "")
    note["titled"] = bool(text)
    note["placeholder"] = placeholder
    title = compose_note(note, label, text)
    shown = present(
        chat, note, title, current, data, "start", settable=source in spec.title_sources
    )
    fix = advice(chat, note, current, data, "start")
    parked, parked_ids = peek_wakes(chat, data)
    chat.write(note)
    out.emit(
        "start",
        context=_join(_join(_reissued(spec, answer) + reminder(spec, note), fix), parked),
        title=shown,
        label=label,
    )
    consume_wakes(chat, parked_ids)
    return 0


def _first_title(note: Mapping[str, Any], current: str, prompt: object) -> str:
    """The words for a chat's first real title: a name someone gave it, else the title its start found, else its
    first prompt, else "" (a prompt with no words, such as a bare slash command, waits for the next one)."""
    placeholder = note.get("placeholder") or ""
    words = bare(current, held(note))
    if (
        current
        and current not in (placeholder, note.get("inherited") or "")
        and words != PLACEHOLDER
    ):
        # The name a chat carries is the owner's own, in whatever script they wrote it in;  the caller that
        # puts it under a letter filters it there.
        return words or ""  # someone named the chat: keep their words under the letter
    return str(note.get("title") or "") or title_from_prompt(prompt)


def _first_lettered_title(note: Mapping[str, Any], current: str, prompt: object) -> str:
    """The words a chat that holds a letter takes as its topic:  the name someone gave it when that name is
    English, else the topic the chat already has, else its first prompt.

    A name in another script is not a topic this chat carries, so it never becomes one here:  the chat keeps
    the topic it has, or is named from what it says instead."""
    topic = lettered_topic(_first_title(note, current, prompt))
    if topic:
        return topic
    return lettered_topic(note.get("title") or "") or lettered_topic(title_from_prompt(prompt))


def _renamed(note: Mapping[str, Any], current: str) -> tuple[str, str]:
    """(words, title) for a chat someone renamed since the hook last set its title.  `words` is what the Operator
    does not have yet, or ""; `title` is the whole title to show when the new name dropped the letter, or "".

    The hook's own title in an older form ("AA: Words" or "AA.4: Words", from before AFC-974, or one whose
    generation the registry has since moved) is not a rename:  it comes back as the same words under the chat's
    whole identity, once, and the words stay as they are."""
    if current and current == note.get("shown") and note.get("label"):
        label = str(note["label"])
        if carries_letter(current, held(note)) and not current.startswith(note_prefix(note, label)):
            words = bare(current, held(note))
            return "", compose_note(note, label, "" if words == PLACEHOLDER else words)
    if not current or current in (note.get("shown"), note.get("seen")) or not note.get("label"):
        return "", ""
    label = str(note["label"])
    words = bare(current, held(note))
    if not words or words == PLACEHOLDER:
        return "", ""
    topic = lettered_topic(words)
    if not topic:
        # A name in another language is not a topic this chat holds (the words under a letter are English), so
        # the name the platform put there is never adopted.  The letter goes back on the chat, over the words
        # it has of its own, or over the placeholder when it has none, and the chat waits to be named, in
        # English, by the seat that reads it.
        known = lettered_topic(note.get("title") or "")
        return ("", compose_note(note, label, known))
    expected_prefix = note_prefix(note, label)
    show = "" if current.startswith(expected_prefix) else compose_note(note, label, topic)
    return (topic if topic != note.get("title") else ""), show


def _wake_home(chat: Chat) -> str:
    """The home directory the parked-wake spool resolves under:  the chat user's own home, the same value the
    delivery adapter uses, so both sides resolve the identical spool."""
    return _text(chat.env.get("HOME")) or os.path.expanduser("~")


def from_subagent(data: Mapping[str, Any]) -> bool:
    """True when the event comes from inside a sub-agent of the chat (SUBAGENT_KEYS)."""
    return any(data.get(key) not in (None, "") for key in SUBAGENT_KEYS)


def peek_wakes(chat: Chat, data: Mapping[str, Any]) -> tuple[str, list[str]]:
    """Parked wakes for this chat as prompt context, plus their ids.  Never raises and never consumes:  the
    caller emits first, then consumes, so a crash between the two cannot lose a wake.  A helper-spawned host
    (MUSE_LETTER_HELPER, the mark the letter helper sets on its own runs) peeks at nothing:  it is not the chat.
    Neither does an event from inside a sub-agent (AFC-1134):  its context goes to the sub-agent's own transcript,
    so the wake stays parked, unconsumed, for the chat's own next call."""
    if _text(chat.env.get("MUSE_LETTER_HELPER")) or from_subagent(data):
        return "", []
    try:
        from . import wake_pending as WP

        pending = WP.peek(WP.state_dir(_wake_home(chat)), chat.session_id)
    except Exception:
        return "", []
    taken: list[tuple[str, str]] = []
    size = 0
    for wake_id, text in pending:  # oldest first, whole wakes only, always at least one
        size += len(text) + 2
        if taken and size > PARKED_CONTEXT_MAX:
            break
        taken.append((wake_id, text))
    return "\n\n".join(text for _, text in taken), [wake_id for wake_id, _ in taken]


def consume_wakes(chat: Chat, wake_ids: list[str]) -> None:
    """Consume parked wakes after they were emitted into a prompt.  Never raises:  a failure here only means
    the next prompt shows the wake again, which is the safe direction."""
    if not wake_ids:
        return
    try:
        from . import wake_pending as WP

        WP.consume(WP.state_dir(_wake_home(chat)), chat.session_id, wake_ids)
    except Exception:
        pass


def on_tool(chat: Chat, data: Mapping[str, Any], out: Out) -> int:
    """A tool call inside a turn (AFC-1024):  hand parked wakes over, and nothing else.  No registry call runs
    here, because this fires before every tool call.  A chat with no open letter takes none, as on a prompt, and a
    sub-agent's call takes none either (`peek_wakes`)."""
    note = chat.read()
    if note.get("state") != "open" or not note.get("label"):
        return 0
    parked, parked_ids = peek_wakes(chat, data)
    if parked:
        out.emit("tool", context=parked, label=str(note["label"]))
        consume_wakes(chat, parked_ids)
    return 0


def on_prompt(chat: Chat, data: Mapping[str, Any], out: Out) -> int:
    spec = chat.spec
    note = chat.read()
    state = note.get("state")
    if state == "mismatch":
        return 0
    if state == "closed" and note.get("gone_at") is None:
        return (
            0  # a chat that ended for good;  a chat reported gone may still be alive and asks again
        )
    current = chat_name(spec.current_title(data, chat.env))
    if not lettered(note):  # a note that says open with no letter is not one to trust
        # No letter yet:  ask again when the stamp says it is due, else (or when the answer is still no) keep the
        # chat titled "??: <words>", the words being a name someone gave it, its start's title or its first prompt.
        parent = parent_of(chat, note, data)
        # The registry holds the words the whole fleet reads, so a name in another language is never
        # registered;  the chat keeps its own name for itself.
        note = ask_again(
            chat,
            note,
            lettered_topic(_first_title(note, current, data.get("prompt"))),
            parent,
            project=origin_project(data.get("cwd")),
        )
        if not lettered(note):
            shown = unlettered(
                chat, note, _first_title(note, current, data.get("prompt")), current, data, "prompt"
            )
            fix = advice(chat, note, current, data, "prompt")
            chat.write(note)
            if shown == current:
                shown = None
            if shown or fix:
                out.emit("prompt", context=fix, title=shown)
            return 0
    # The model has not been told this letter yet:  a letter given while this chat was a sub-thread's parent, or one
    # that came after the chat had none, is news.
    announce = bool(note.pop("announce", False))
    title = None
    answer: dict[str, Any] = {}
    text = "" if note.get("titled") else _first_lettered_title(note, current, data.get("prompt"))
    if announce and not text and not note.get("titled"):
        # A letter that came on a prompt with no words (a bare slash command):  the "??" goes now, the words later.
        title = compose_note(note, str(note["label"]), "")
    if text:
        title = compose_note(note, str(note["label"]), text)
        note.update(
            titled=True,
            title=text,
            placeholder=note.get("placeholder") or compose_note(note, str(note["label"]), ""),
        )
        answer = _push(chat, note, "title", text)
    else:
        words, show = _renamed(note, current)
        if words or show:
            note["seen"] = (
                current  # one try for each name the platform shows, never one for every prompt
            )
            if words:
                note["title"] = words
                answer = _push(chat, note, "title", words)
            title = show or None
        elif note.get("unsent"):
            answer = _push(chat, note, "title", str(note["unsent"]))  # an earlier send failed
        elif chat.now - float(note.get("touched_at") or 0) >= TOUCH_SECONDS:
            answer = _push(chat, note, "touch")
    moved = ""
    prior = follow_letter(note, answer)
    if prior:
        # The registry changed this chat's letter in place: the title takes the new one, over the words the chat
        # shows (or is about to show) with any letter it held taken off.
        title = _follow_title(note, prior, title or current)
        moved = relabeled(prior, str(note["label"]))
        announce = True
    if _gone(answer):
        # The Operator has no registration for this chat any more (its letter was retired, or the registry was
        # restored from an older copy): check with it again, in case it needs a new one.
        words = str(note.get("title") or "") or bare(current, held(note))
        if words == PLACEHOLDER:
            words = ""
        words = lettered_topic(words)
        parent = str(note.get("parent") or "")
        note = _apply(chat, _enroll(chat, words, parent, origin_project(data.get("cwd"))), note)
        if note["state"] == "open":
            note.pop("unsent", None)
            note.update(
                titled=bool(words),
                title=words,
                placeholder=compose_note(note, str(note["label"]), ""),
            )
            title = compose_note(note, str(note["label"]), words)
            announce = True  # the letter may have changed
        else:
            # The letter is gone and no new one came:  the chat is a "??" chat now.
            note.update(titled=bool(words), placeholder=compose(UNLETTERED, ""))
            if words:
                note["title"] = words
            title = compose(UNLETTERED, words)
    shown = None
    if title:
        shown = present(chat, note, title, current, data, "prompt")
    else:
        _retry_pending(chat, note, current, data)
    if note.get("state") == "open" and note.get("label"):
        # The Linear issues the turn before touched (AFC-694), from the transcript and folder the hook data names.
        sync_issues(
            note,
            data,
            _text(chat.env.get("HOME")) or os.path.expanduser("~"),
            chat.now,
            lambda text: chat.registry("issues", issues=text),
        )
    fix = advice(chat, note, current, data, "prompt")
    parked, parked_ids = peek_wakes(chat, data)
    chat.write(note)
    if announce or (shown and shown != current) or fix or parked:
        out.emit(
            "prompt",
            context=_join(_join(moved + reminder(spec, note) if announce else "", fix), parked),
            title=shown,
            label=str(note.get("label") or ""),
        )
        consume_wakes(chat, parked_ids)
    return 0


def on_rename(chat: Chat, data: Mapping[str, Any], out: Out) -> int:
    """A platform that says when a chat was renamed: keep the letter on its title and the Operator's words current."""
    note = chat.read()
    current = chat_name(chat.spec.current_title(data, chat.env))
    if note and not lettered(note) and note.get("state") not in ("mismatch", "closed"):
        # A chat with no letter keeps its "??" over a new name, and asks again when the stamp says it is due.
        words = bare(current, held(note))
        if not words or current in (
            note.get("shown"),
            note.get("seen"),
            note.get("unlettered_seen"),
        ):
            return 0
        note["unlettered_seen"] = current
        parent = parent_of(chat, note, data)
        note = ask_again(
            chat, note, lettered_topic(words), parent, project=origin_project(data.get("cwd"))
        )
        if lettered(note):
            topic = lettered_topic(words)
            if topic:
                note["titled"] = True
                note["title"] = topic
            else:
                # A rename in another language is never adopted, and it never erases the topic the chat
                # already had.
                topic = lettered_topic(note.get("title") or "")
                note["titled"] = bool(topic)
            shown = present(
                chat, note, compose_note(note, str(note["label"]), topic), current, data, "rename"
            )
            context = reminder(chat.spec, note)
            note.pop("announce", None)
        else:
            shown, context = unlettered(chat, note, words, current, data, "rename"), ""
        chat.write(note)
        if shown or context:
            out.emit("rename", context=context, title=shown, label=str(note.get("label") or ""))
        return 0
    if note.get("state") != "open":
        return 0
    words, show = _renamed(note, current)
    if not (words or show):
        return 0
    note["seen"] = current
    moved = ""
    answer: dict[str, Any] = {}
    if words:
        note["title"] = words
        answer = _push(
            chat, note, "title", words
        )  # a failed send is kept in the note for a later prompt
    elif chat.now - float(note.get("touched_at") or 0) >= TOUCH_SECONDS:
        # Only the letter was dropped, so the Operator needs no words, but the letter put back must be the one the
        # registry holds now, so a touch that is due (TOUCH_SECONDS, as on a prompt) is made here.
        answer = _push(chat, note, "touch")
    prior = follow_letter(note, answer)
    if prior:
        show = _follow_title(note, prior, show or current)
        moved = relabeled(prior, str(note["label"])) + reminder(chat.spec, note)
    shown = present(chat, note, show, current, data, "rename") if show else None
    chat.write(note)
    if shown or moved:
        out.emit("rename", context=moved, title=shown, label=str(note.get("label") or ""))
    return 0


def on_end(chat: Chat, data: Mapping[str, Any]) -> int:
    """Close the registration when the chat ends for good (the spec's close_reasons, or SESSION_LETTER_CLOSE_ON), which
    frees its letter; any other end keeps it for a resume.  Every end reason is kept in the note, so the close rule can
    be checked against what the platform really sends."""
    note = chat.read()
    if not note:
        return 0
    reason = one_line(data.get("reason"))[:40]
    note["ended"] = {"reason": reason, "at": chat.now}
    named = _text(chat.env.get(ENV_CLOSE_ON))
    closing: tuple[str, ...] | None = (
        tuple(r.strip() for r in named.split(",") if r.strip())
        if named
        else chat.spec.close_reasons
    )
    if isinstance(chat.transport, _RegistrySSH):
        # A local override cannot turn disconnection or shutdown into a close.
        closing = chat.spec.close_reasons
    if (closing is None or reason in closing) and note.get("state") == "open":
        answer = chat.registry("close", end_reason=reason)
        if answer.get("closed") or _gone(answer):
            note["state"] = "closed"  # a registration the Operator no longer has needs no closing
    chat.write(note)
    return 0


def read_hook_input(stream: TextIO) -> dict[str, Any]:
    try:
        raw = stream.read(STDIN_LIMIT)
    except (OSError, ValueError):
        return {}
    try:
        data = json.loads(raw) if raw and raw.strip() else {}
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def canonical_event(spec: PlatformSpec, data: Mapping[str, Any]) -> str:
    """The library's name for the event in a payload: the platform's own name mapped through the spec, or one of the
    library's names sent as it is (a plugin posting {"event": "start"} needs no mapping)."""
    raw = _text(data.get("hook_event_name")) or _text(data.get("event"))
    if raw in spec.events:
        return spec.events[raw]
    return raw if raw in EVENTS else ""


def hook(
    spec: PlatformSpec,
    env: Mapping[str, str],
    stdin: TextIO,
    stdout: TextIO,
    *,
    now: float | None = None,
    platform: str = sys.platform,
    transport: Transport | None = None,
    location_flag: str = "",
    stderr: TextIO | None = None,
) -> int:
    """Run one hook event for `spec`.  Always 0: whatever goes wrong is a line of context, or nothing."""
    try:
        return _run_hook(spec, env, stdin, stdout, now, platform, transport, location_flag)
    except Exception as exc:  # noqa: BLE001 - the hook never blocks a chat, whatever an adapter or the host does
        try:
            (stderr or sys.stderr).write("platform-letter hook: %s\n" % type(exc).__name__)
        except (OSError, ValueError):
            pass
        return 0


def _run_hook(
    spec: PlatformSpec,
    env: Mapping[str, str],
    stdin: TextIO,
    stdout: TextIO,
    now: float | None,
    platform: str,
    transport: Transport | None,
    location_flag: str,
) -> int:
    data = read_hook_input(stdin)
    event = canonical_event(spec, data)
    if not event or not in_scope(spec, env, data):
        return 0
    try:
        sid = SI.check(spec.session_id(data, env), "the session id")
    except ValueError:
        return 0
    who = spec.seat_for(data, env)
    if not who:
        return 0
    where = location(env, platform, location_flag)
    out = Out(stdout, spec, _text(data.get("hook_event_name")))
    if where is not None and where not in spec.locations:
        return 0  # the platform does not run there, so this is not one of its chats
    if where is None and "server" not in spec.locations:
        return 0  # a Mac-only platform on a host that is not the Mac:  not one of its chats
    # A host that does not state its location still runs the chat:  every registry call answers NO_LOCATION, so the
    # chat is a "??" chat until the host says where it is.
    chat = Chat(
        spec,
        env,
        where or "",
        sid,
        now=time.time() if now is None else now,
        transport=transport,
        seat=who,
    )
    home = str(env.get("HOME") or os.path.expanduser("~"))
    if event == "start":
        if _text(data.get("source")) != "compact":
            _report_gone_after_start(chat, stdout)
        code = on_start(chat, data, out, home)
        if _text(data.get("source")) != "compact":
            reconcile_after_start(chat)
            repair_after_start(chat)
        return code
    if event == "tool":
        return on_tool(chat, data, out)
    if event == "prompt":
        return on_prompt(chat, data, out)
    if event == "rename":
        return on_rename(chat, data, out)
    if event == "turn":
        return on_turn(chat, data)
    return on_end(chat, data)


def show(spec: PlatformSpec, argv: list[str], env: Mapping[str, str], stdout: TextIO) -> int:
    """Print a chat's note:  the chat named with --session-id, else the one this shell runs in, by the spec's own
    reader and then its session id variables (`session_env`, AGENT_SESSION), as `request` finds it."""
    sid = argv[1] if len(argv) > 1 and argv[0] == "--session-id" else ""
    if not sid:
        try:
            # The spec's own reader, for one that reads the environment.
            own = spec.session_id({}, env)
        except Exception:  # noqa: BLE001 - a reader that cannot answer here names no chat
            own = ""
        names = (*spec.session_env, "AGENT_SESSION")
        found = [own, *(_text(env.get(name)) for name in names)]
        sid = next((value for value in found if value), "")
    try:
        sid = SI.check(sid, "the session id")
    except ValueError as exc:
        return _emit(stdout, {"error": str(exc)}, 2)
    try:
        with open(note_path(env, spec.seat_for({}, env) or "UNKNOWN", sid), encoding="utf-8") as fh:
            note = json.load(fh)
    except (OSError, ValueError):
        return _emit(stdout, {"session_id": sid, "letter": None}, 1)
    return _emit(stdout, note, 0)


# --------------------------------------------------------------------------------------------
# Asking for a letter now:  `simple-chat letter request`, one command on every platform
# --------------------------------------------------------------------------------------------


def adapter_platforms() -> list[str]:
    """Every platform in the table:  each adapter module beside this one, and any spec registered in process."""
    names = set(SPECS)
    for info in pkgutil.iter_modules([os.path.dirname(os.path.abspath(__file__))]):
        if info.name.startswith("platform_letter_"):
            names.add(info.name[len("platform_letter_") :].replace("_", "-"))
    return sorted(name for name in names if valid_platform(name))


#: The shapes of the note fields the request path reads:  a field that is present must have its type.
_NOTE_FIELDS: dict[str, tuple[type, ...]] = {
    "state": (str,),
    "label": (str,),
    "platform": (str,),
    "title": (str,),
    "shown": (str,),
    "parent": (str,),
    "location": (str,),
    "error": (str,),
    "failed_at": (int, float),
    "sync_failed_at": (int, float),
    "touched_at": (int, float),
    "generation": (int,),
    "labels": (list,),
}


def note_problem(note: Mapping[str, Any]) -> str:
    """What is wrong with a letter note's shape, or "" when every field the request path reads has its type and a
    label is "" or one or two capitals."""
    for key, kinds in _NOTE_FIELDS.items():
        value = note.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, kinds)):
            return "%s must be %s" % (key, " or ".join(k.__name__ for k in kinds))
    label = note.get("label") or ""
    if label and not LABEL_RE.fullmatch(label):
        return "label must be one or two capital letters"
    return ""


class NoNote(str):
    """`find_chat`'s answer when no letter note names the chat (as opposed to a note that is there and is wrong):
    `request` then looks for the chat through the platforms' own session ids (`find_new_chat`)."""


def find_chat(
    env: Mapping[str, str], sid: str = "", only: str = ""
) -> tuple[PlatformSpec, str, str] | str:
    """(spec, session id, seat) of the chat a `request` is about, or why there is none.

    With a session id, the chat whose letter note has that name, under any seat.  Without one, the chat this shell
    runs in:  the first spec in the table whose own session-id reader, or whose session id variables (its
    `session_env`, then AGENT_SESSION, the fleet's own name for it), name an id whose note exists.  The note is the proof the chat is that platform's:  a
    stray variable from another platform's shell finds no note and is never registered.  `only`, the platform
    `--platform` names, narrows every answer to that platform:  a note of another platform is a refusal, never a
    registration under the wrong adapter (Kody, PR 2307)."""
    root = L.state_root(env)
    if sid:
        try:
            sid = SI.check(sid, "the session id")
        except ValueError as exc:
            return str(exc)
        try:
            seats = sorted(os.listdir(root))
        except OSError:
            seats = []
        for seat in seats:
            if not I.valid_seat(seat):
                continue
            path = os.path.join(root, seat, "letters", sid + ".json")
            try:
                with open(path, encoding="utf-8") as fh:
                    note = json.load(fh)
            except (OSError, ValueError):
                continue
            if not isinstance(note, dict) or note_problem(note):
                problem = note_problem(note) if isinstance(note, dict) else "not a JSON object"
                return "invalid letter note for chat %s: %s" % (sid, problem)
            platform = str(note.get("platform") or "")
            if only and platform != only:
                return "chat %s is a %s chat, not the %s chat --platform names" % (
                    sid,
                    platform or "unknown",
                    only,
                )
            spec = load_spec(platform) if valid_platform(platform) else None
            if spec is None:
                return "chat %s is a %s chat, which has no entry in the letter table" % (
                    sid,
                    platform or "unknown",
                )
            return spec, sid, seat
        return NoNote("no chat with the session id %s has a letter note on this host" % sid)
    for platform in [only] if only else adapter_platforms():
        spec = load_spec(platform)
        if spec is None:
            continue
        seat = spec.seat_for({}, env)
        try:
            own = spec.session_id(
                {}, env
            )  # the spec's own reader, for one that reads the environment
        except Exception:  # noqa: BLE001 - a reader that cannot answer here names no chat
            own = ""
        # AGENT_SESSION is safe here without a named platform:  the note itself proves the
        # platform, so a shared variable finds a chat but registers nothing.
        names = (*spec.session_env, "AGENT_SESSION")
        for value in (own, *(env.get(name) for name in names)):
            try:
                found = SI.check(_text(value), "the session id")
            except ValueError:
                continue
            if seat and os.path.isfile(note_path(env, seat, found)):
                return spec, found, seat
    return NoNote("no chat with a letter note runs in this shell; pass --session-id S")


def _own_session_ids(spec: PlatformSpec, env: Mapping[str, str], generic: bool) -> list[str]:
    """The session ids this shell's environment names for `spec`'s platform:  its own reader, then its `session_env`
    variables, then (only when `generic`, a platform the caller named) AGENT_SESSION, which every platform shares."""
    try:
        own = spec.session_id({}, env)
    except Exception:  # noqa: BLE001 - a reader that cannot answer here names no chat
        own = ""
    names = (*spec.session_env, *(("AGENT_SESSION",) if generic else ()))
    found: list[str] = []
    for value in (own, *(env.get(name) for name in names)):
        try:
            sid = SI.check(_text(value), "the session id")
        except ValueError:
            continue
        if sid not in found:
            found.append(sid)
    return found


def find_new_chat(
    env: Mapping[str, str], sid: str = "", platform: str = ""
) -> tuple[PlatformSpec, str, str] | str:
    """(spec, session id, seat) of a chat that has no letter note yet, for `request`, or why there is none.

    The platform's own session id source says which chat it is (owner, Nov 11, 2026:  a chat with no letter can
    ask):  the spec's own reader and its `session_env` variables, which only that platform's chat shell holds.
    With --platform P the chat is P's:  the id given, else P's own variables, else AGENT_SESSION.  Without it, the
    one platform whose own variables name the chat (the id given, or any id);  a shell whose variables name chats
    of two platforms (one chat run inside another's shell) is ambiguous and asks for --platform, and AGENT_SESSION
    alone, which every platform shares, never picks one."""
    if platform:
        spec = load_spec(platform) if valid_platform(platform) else None
        if spec is None:
            return "no adapter for the platform %r" % platform
        specs = [spec]
    else:
        specs = []
        for name in adapter_platforms():
            try:
                spec = load_spec(name)
            except Exception:  # noqa: BLE001 - an adapter that cannot load names no chat
                continue
            if spec is not None:
                specs.append(spec)
    if sid:
        try:
            sid = SI.check(sid, "the session id")
        except ValueError as exc:
            return str(exc)
    matches: list[tuple[PlatformSpec, str]] = []
    for spec in specs:
        named = _own_session_ids(spec, env, generic=bool(platform))
        if sid and (platform or sid in named):
            matches.append((spec, sid))
        elif not sid:
            # Every id the platform names, never only the first:  a platform whose variables
            # name two chats (Cursor's CURSOR_CONVERSATION_ID and CURSOR_AGENT_CHAT_ID) must
            # be able to ask for either (Kody, PR 2307).
            matches.extend((spec, one) for one in named)
    if not matches:
        if sid:
            return (
                "no chat with the session id %s has a letter note on this host, and no platform's own session id "
                "here names it; pass --platform P" % sid
            )
        return "no chat runs in this shell (no platform's session id is set); pass --session-id S --platform P"
    if len(matches) > 1:
        platforms = sorted({spec.platform for spec, _ in matches})
        if len(platforms) > 1:
            return (
                "this shell names chats of more than one platform (%s); pass --platform P"
                % ", ".join(platforms)
            )
        return "this shell names more than one %s chat (%s); pass --session-id S" % (
            matches[0][0].platform,
            ", ".join(sid for _, sid in matches),
        )
    spec, found = matches[0]
    seat = spec.seat_for({}, env)
    if not seat:
        return "the %s platform names no seat in this shell" % spec.platform
    return spec, found, seat


def _start_payload(spec: PlatformSpec, sid: str, own: bool = False) -> dict[str, Any]:
    """The payload a chat's own start would carry on a resume:  the adapter's (`chat_payload`), else the plain one,
    under the platform's own start event name.  `own` is a chat this shell's own variables name (the chat asking
    for itself):  it takes the plain payload, since an adapter's `chat_payload` is the library's question about a
    chat this hook did not fire for, and an adapter may answer that only for chats it can see on the host (Claude's
    takes only a desktop-app chat with a record here, so a terminal chat asking for itself would be refused)."""
    if spec.chat_payload is not None and not own:
        return dict(spec.chat_payload(sid))
    event = next((name for name, verb in spec.events.items() if verb == "start"), "SessionStart")
    return {"hook_event_name": event, "session_id": sid, "source": "resume"}


def _asked_location(spec: PlatformSpec, env: Mapping[str, str], platform: str) -> str | None:
    """Where a chat that asks by hand (`request`) is:  what the host states, else what this platform's retired client
    read from its environment (`retired_env`), which a host's settings may still be the only place to say.  The hook
    command lines name the location as a flag;  the chat's own shell has no such flag (AFC-1086)."""
    old = ""
    if not _text(env.get(ENV_LOCATION)):
        candidate = _text(env.get(spec.retired_env.get("--location", "")))
        # A stale value is ignored, as the legacy metadata path ignores it.
        if candidate.lower() in LOCATIONS:
            old = candidate
    return location(env, platform, old)


def request_new(
    spec: PlatformSpec,
    sid: str,
    seat: str,
    env: Mapping[str, str],
    stdout: TextIO,
    *,
    now: float,
    platform: str,
    transport: Transport | None,
    where: str | None = None,
) -> int:
    """`request` for a chat with no note yet:  the chat's own start flow on its resume payload, as its start hook
    would have run it (the note is made, the chat registered, and titled through the adapter's writer when it has
    one), so nothing about a chat that asks differs from one whose start hook ran.  The hook's own refusals hold:
    a launcher's session, a headless run, a host that does not say where it is, a platform that does not run there.
    `where` is the caller's `--location` (a server chat names it;  the fleet default fills the rest)."""
    where = where or _asked_location(spec, env, platform)
    if where is None:
        stdout.write("no letter: %s\n" % NO_LOCATION)
        return 1
    if where not in spec.locations:
        stdout.write("no letter: %s does not run on the %s\n" % (spec.display, where))
        return 1
    try:
        payload = _start_payload(spec, sid, own=sid in _own_session_ids(spec, env, generic=True))
        sid = _text(payload.get("session_id")) or sid
        if not in_scope(spec, env, payload):
            stdout.write(
                "no letter: %s chat %s does not take a letter (a launcher's session, a headless run or a "
                "sub-agent with no parent)\n" % (spec.display, sid)
            )
            return 1
        chat = Chat(spec, env, where, sid, now=now, transport=transport, seat=seat)
        home = str(env.get("HOME") or os.path.expanduser("~"))
        on_start(
            chat, payload, Out(io.StringIO(), spec, _text(payload.get("hook_event_name"))), home
        )
        note = chat.read()
    except Exception as exc:  # noqa: BLE001 - the verb answers in one line, whatever an adapter does
        stdout.write(
            "no letter: %s chat %s could not be started (%s)\n"
            % (spec.display, sid, type(exc).__name__)
        )
        return 1
    if lettered(note):
        stdout.write("letter %s: %s chat %s\n" % (note["label"], spec.display, sid))
        return 0
    stdout.write("no letter: %s\n" % (note.get("error") or "no answer"))
    return 1


def request_main(
    argv: list[str],
    env: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    *,
    now: float | None = None,
    platform: str = sys.platform,
    transport: Transport | None = None,
) -> int:
    """`simple-chat letter request [--session-id S] [--platform P]`:  ask the one assigner for this chat's letter
    now, whatever the retry stamp says, and print the letter or the reason there is none in one line (owner, Nov 11,
    2026:  "enable a thread to request letters after the initial thread opening").  The command is the same on every
    platform;  only the spec's own readers (where its session id comes from) differ, and they are data in the table.
    A chat with no note yet (its start hook never ran, or ran before the hook was installed) is found through its
    platform's own session id and started now (`find_new_chat`, `request_new`).

    A letter that comes is put in the chat's note, and on its title through the adapter's writer when it has one;  a
    platform that takes titles only from hook output swaps "??" for it at its next prompt.  Exit 0 with a letter, 1
    without one, 2 for bad arguments."""
    env = os.environ if env is None else env
    stdout = stdout or sys.stdout
    try:
        flags = _flags(argv, ("--session-id", "--platform", "--location"))
    except ValueError:
        stdout.write(
            "usage: simple-chat letter request [--session-id S] [--platform P] [--location L]\n"
        )
        return 2
    named = flags.get("platform", "")
    if named and (not valid_platform(named) or load_spec(named) is None):
        # An adapter the table does not hold is a bad argument (exit 2, as `repair` answers
        # it), not a request without a letter (Kody, PR 2307).
        stdout.write("usage: no adapter for the platform %r\n" % named)
        return 2
    where_flag = flags.get("location", "")
    if where_flag:
        # The flag takes the same validation `location()` gives the environment's own
        # value, so a bogus or wrong-cased host is bad arguments, not a registry error
        # later (Kody, PR 2307 round 2).
        where_flag = where_flag.lower()
        if where_flag not in LOCATIONS:
            stdout.write("usage: --location must be one of %s\n" % ", ".join(sorted(LOCATIONS)))
            return 2
    found = find_chat(env, flags.get("session-id", ""), only=named)
    if isinstance(found, NoNote):
        new = find_new_chat(env, flags.get("session-id", ""), named)
        if isinstance(new, str):
            stdout.write("no letter: %s\n" % new)
            return 1
        return request_new(
            *new,
            env,
            stdout,
            now=time.time() if now is None else now,
            platform=platform,
            transport=transport,
            where=where_flag,
        )
    if isinstance(found, str):
        stdout.write("no letter: %s\n" % found)
        return 1
    spec, sid, seat = found
    chat = Chat(
        spec,
        env,
        where_flag or _asked_location(spec, env, platform) or "",
        sid,
        now=time.time() if now is None else now,
        transport=transport,
        seat=seat,
    )
    note = chat.read()
    problem = note_problem(note)
    if problem:
        stdout.write("no letter: invalid letter note for chat %s: %s\n" % (sid, problem))
        return 1
    if note.get("location") in LOCATIONS:
        chat.location = str(
            note["location"]
        )  # the location the chat's own hook registered it under
    if note.get("state") == "mismatch":
        stdout.write(
            "no letter: %s chat %s is registered under another seat\n" % (spec.display, sid)
        )
        return 1
    if lettered(note):
        note.pop("sync_failed_at", None)  # an explicit ask is never held back by the stamp
        answer = _push(chat, note, "touch")
        prior = follow_letter(note, answer)
        if prior:
            note["announce"] = True
            note["titled"] = False  # the next prompt puts the new letter on the title
        if not _gone(answer):
            chat.write(note)
            if _failed(answer):
                stdout.write(
                    "letter %s (from this chat's note; the assigner did not answer: %s)\n"
                    % (note["label"], answer.get("error"))
                )
                return 0
            stdout.write("letter %s: %s chat %s\n" % (note["label"], spec.display, sid))
            return 0
        note = dict(note, state="failed", label="", failed_at=0)
    words = str(note.get("title") or "") or bare(note.get("shown") or "", held(note))
    parent = str(note.get("parent") or "")
    note = ask_again(chat, note, "" if words == PLACEHOLDER else words, parent, force=True)
    if lettered(note):
        title = compose_note(note, str(note["label"]), str(note.get("title") or ""))
        payload = dict(spec.chat_payload(sid)) if spec.chat_payload else {"session_id": sid}
        present(chat, note, title, str(note.get("shown") or ""), payload, "retry", settable=False)
        note["titled"] = note.get("shown") == title
        chat.write(note)
        stdout.write("letter %s: %s chat %s\n" % (note["label"], spec.display, sid))
        return 0
    chat.write(note)
    stdout.write("no letter: %s\n" % (note.get("error") or "no answer"))
    return 1


# --------------------------------------------------------------------------------------------
# A chat's parent, for a hook on another host:  `parent`, a read-only verb
# --------------------------------------------------------------------------------------------

#: The payload key that carries the platform's own id for a chat (`parent --app-id`), for an adapter whose
#: records are keyed by it.  A hook's own payload never has it.
PARENT_APP_ID = "letter_app_id"
#: The payload key that marks the `parent` verb's own question, so an adapter that would ask another host for a
#: parent answers this one from its own records and never passes the question on.
PARENT_VERB = "letter_parent_verb"
#: What such an id may look like on a command line:  the characters of a session id, and no more of them.
APP_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


def parent_main(
    argv: list[str], env: Mapping[str, str] | None = None, stdout: TextIO | None = None
) -> int:
    """`parent --platform P --session-id S [--app-id A] [--source SRC]`:  the session id of the chat that started
    chat S, on a line of its own, or nothing when this host knows none.  Exit 0 either way, 2 for bad arguments.

    It only reads:  the adapter's `parent_id` is asked about a start payload made from the arguments (`--app-id`,
    the platform's own id for the chat, rides in it as PARENT_APP_ID;  `--source` is the start's source), and no
    registry is called and no note is read or written.  It is what a hook on another host runs here over ssh when
    the platform keeps its record of who started whom on this host.  Every argument is checked before the
    adapter sees it, and only a session id is ever printed."""
    env = os.environ if env is None else env
    stdout = stdout or sys.stdout
    try:
        flags = _flags(argv, ("--platform", "--session-id", "--app-id", "--source"))
        sid = SI.check(flags.get("session-id", ""), "the session id")
    except ValueError:
        return 2
    name = flags.get("platform", "")
    app_id, source = flags.get("app-id", ""), flags.get("source", "")
    spec = load_spec(name) if valid_platform(name) else None
    if spec is None or (app_id and not APP_ID_RE.fullmatch(app_id)):
        return 2
    if source and source not in ("startup", "resume", "clear", "fork"):
        return 2
    payload: dict[str, Any] = {
        "hook_event_name": "SessionStart",
        "session_id": sid,
        "source": source or "startup",
        PARENT_VERB: True,
    }
    if app_id:
        payload[PARENT_APP_ID] = app_id
    try:
        parent = SI.check(spec.parent_id(payload, env), "the parent session id")
    except Exception:  # noqa: BLE001 - no parent known is no line, never an error
        return 0
    if parent != sid:
        stdout.write(parent + "\n")
    return 0


#: The verb a key for the `parent` question is forced to (its authorized_keys line is `parent_key_line`).
PARENT_GATE = "parent-ssh-gate"
#: Where sshd puts the command a client asked for, when the key has a forced command.
ENV_SSH_COMMAND = "SSH_ORIGINAL_COMMAND"
#: What the gate answers for anything else.  Never ssh's own 255, which a caller reads as a host that did not
#: answer.
PARENT_GATE_REFUSED = 126
#: The one platform the question is ever asked about:  only Claude's hook asks another host for a parent.  The gate takes
#: no other name, so the key cannot be used to ask this host about another platform's chats.
PARENT_PLATFORM = "claude"
#: The ONE command the question is, word for word (`parent_ssh_command`), with the patterns of its parts:  the platform
#: (only PARENT_PLATFORM), a session id, the platform's own id for the chat and a start source.  No quotes, no path and
#: nothing a shell would read:  the gate matches the whole string and no shell ever sees it.
PARENT_SSH_RE = re.compile(
    r"platform-letter parent --platform (?P<platform>%s) --session-id (?P<sid>%s)"
    r"(?: --app-id (?P<app>%s))?(?: --source (?P<source>startup|resume|clear|fork))?"
    % (re.escape(PARENT_PLATFORM), SI.ID_PATTERN.strip("^$"), APP_ID_RE.pattern)
)


def parent_ssh_command(platform: str, sid: str, app_id: str = "", source: str = "") -> str:
    """The command a host sends over ssh to ask another for a chat's parent:  exactly the string the gate on the
    other side accepts, or "" when a part of it is not what the gate would take.  Each part is checked by itself
    before it is joined, so no part can carry a space into the next."""
    parts = [
        (re.compile(re.escape(PARENT_PLATFORM)), platform),
        (re.compile(SI.ID_PATTERN.strip("^$")), sid),
    ]
    words = ["platform-letter", "parent", "--platform", platform, "--session-id", sid]
    if app_id:
        parts.append((APP_ID_RE, app_id))
        words += ["--app-id", app_id]
    if source:
        parts.append((re.compile("startup|resume|clear|fork"), source))
        words += ["--source", source]
    if not all(isinstance(value, str) and pattern.fullmatch(value) for pattern, value in parts):
        return ""
    command = " ".join(words)
    return command if PARENT_SSH_RE.fullmatch(command) else ""


#: The sources an authorized_keys `from=` may name here:  an address or a host name, nothing that closes a quote.
KEY_FROM_RE = re.compile(r"[A-Za-z0-9.:*?\-]{1,255}")


def checkout_script() -> str:
    """The absolute path of the `scripts/platform-letter` of the checkout this code is running from."""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ENTRY)


def parent_key_line(source: str = "<server-ip>") -> str:
    """The authorized_keys line that lets a host's key ask this one for a chat's parent and do nothing else.  The owner
    of the host that answers (the Mac) adds it, with the asking host's public key:  no installer edits authorized_keys.

    It names the checkout's own `scripts/platform-letter` by absolute path and not the host's `platform-letter` wrapper,
    which sources the registry settings:  a forced command that only matches a string and reads the Mac's records has no
    use for them, so the key's process never holds them.  `from=` limits the key to the asking host, and `restrict`
    turns off a terminal, forwarding and the rest.  The path is this checkout's:  on the answering host run
    `platform-letter parent-key-line` there to print it with that host's own."""
    script = checkout_script()
    if '"' in script or "\\" in script or any(ord(c) < 32 for c in script):
        script = "<absolute path of scripts/platform-letter>"
    if source != "<server-ip>" and not KEY_FROM_RE.fullmatch(source):
        source = "<server-ip>"
    return 'restrict,from="%s",command="%s %s" <key-type> <public-key> letter-parent' % (
        source,
        script,
        PARENT_GATE,
    )


def parent_key_line_main(argv: list[str], stdout: TextIO) -> int:
    """`parent-key-line [--from SOURCE]`:  print the authorized_keys line of `parent_key_line`, with this host's own
    checkout path.  It reads nothing and writes nothing."""
    source = "<server-ip>"
    if argv and argv[0] == "--from" and len(argv) == 2 and KEY_FROM_RE.fullmatch(argv[1]):
        source = argv[1]
    elif argv:
        stdout.write("usage: platform-letter parent-key-line [--from SOURCE]\n")
        return 2
    stdout.write(parent_key_line(source) + "\n")
    return 0


def parent_ssh_gate_main(
    env: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """`parent-ssh-gate`:  the only thing the key for the `parent` question can run (`parent_key_line`).

    sshd runs it in place of whatever the client asked for, and puts what the client asked for in
    SSH_ORIGINAL_COMMAND.  The gate matches that string, whole, against the one command shape
    (PARENT_SSH_RE), takes the words out of the match and calls `parent_main` with them.  The string is never
    handed to a shell, split by one or evaluated.  Anything else (another verb, an extra word, a quote, an empty
    command, an interactive login) is one line on stderr and exit 126."""
    env = os.environ if env is None else env
    stdout, stderr = stdout or sys.stdout, stderr or sys.stderr
    command = env.get(ENV_SSH_COMMAND)
    match = PARENT_SSH_RE.fullmatch(command) if isinstance(command, str) else None
    if match is None:
        stderr.write("%s: that command is not allowed on this key\n" % PARENT_GATE)
        return PARENT_GATE_REFUSED
    argv = ["--platform", match["platform"], "--session-id", match["sid"]]
    if match["app"]:
        argv += ["--app-id", match["app"]]
    if match["source"]:
        argv += ["--source", match["source"]]
    return parent_main(argv, env, stdout)


# --------------------------------------------------------------------------------------------
# Chats that are gone for good:  one report per host, platform and location, from the hooks
# --------------------------------------------------------------------------------------------
#
# Some ends reach no hook:  a platform's app can archive a chat with no end event of its own.  The adapter knows
# those chats (`gone_sessions` for the ones that run on this host, `gone_elsewhere` for the ones its app runs on
# another host), and the assigner has one call for them, `report-gone`, which closes the rows a caller names at one
# location (and refuses a report that would close more than a share of that location's live rows).  A chat's start
# is the trigger:  no timer, no scheduler.


def gone_stamp_path(env: Mapping[str, str], seat: str, platform: str, where: str) -> str:
    """Where a host keeps the time of its last gone report for one platform and location:  beside the seat's letter
    notes, under a name no session id can have (a session id never starts with a dot)."""
    folder = os.path.dirname(note_path(env, seat, "stamp"))
    return os.path.join(folder, ".gone-%s-%s" % (platform, where))


def repair_stamp_path(
    env: Mapping[str, str], seat: str, platform: str, where: str, kind: str = ""
) -> str:
    """Where a host keeps the time of its last unlettered repair for one platform and location:  beside the
    seat's letter notes, under a name no session id can have (a session id never starts with a dot).  A named
    kind ("backfill") keeps that pass's stamp beside the windowed repair's own, so the two never throttle
    each other."""
    folder = os.path.dirname(note_path(env, seat, "stamp"))
    name = (
        ".repair-%s-%s" % (platform, where)
        if not kind
        else ".repair-%s-%s-%s" % (kind, platform, where)
    )
    return os.path.join(folder, name)


def reconcile_stamp_path(env: Mapping[str, str], seat: str, platform: str, where: str) -> str:
    """Where a host keeps the time of its last letter reconcile for one platform and location:  beside the
    seat's letter notes, under a name no session id can have (a session id never starts with a dot)."""
    folder = os.path.dirname(note_path(env, seat, "stamp"))
    return os.path.join(folder, ".reconcile-%s-%s" % (platform, where))


def _read_json(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _folder_is_link(folder: str) -> bool:
    """A note folder, or the seat's folder above it, that is a link is not ours to write through:  a note carries a
    chat's title and would land wherever the link points.  Refused like any other save that cannot be made."""
    return os.path.islink(folder) or os.path.islink(os.path.dirname(folder))


def _save_json(path: str, data: Mapping[str, Any]) -> bool:
    """Save a small private file whole (an unpredictable temporary name, then a rename);  False when it cannot be."""
    tmp = ""
    try:
        folder = os.path.dirname(path)
        if _folder_is_link(folder):
            return False
        os.makedirs(folder, mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".letter-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(dict(data), fh, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        tmp = ""
        _sync_folder(folder)
    except (OSError, TypeError, ValueError):
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False
    return True


def _seconds(value: object) -> float:
    """A time from a note or a stamp, or 0 when it is not a number.

    A time written as digits in a string is a time as well:  a stamp that holds a time holds a time,
    whichever way it was written, so a retry stamp written as a string still waits out its backoff.
    A time that is not finite is no time at all."""
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        seconds = float(value)
    elif isinstance(value, str):
        try:
            seconds = float(value.strip())
        except ValueError:
            return 0.0
    else:
        return 0.0
    return seconds if math.isfinite(seconds) else 0.0


def adopted_note(
    spec: PlatformSpec, env: Mapping[str, str], sid: str, where: str
) -> dict[str, Any] | None:
    """A note for a chat the platform's retired client lettered and kept in a place of its own (the spec's
    `retired_note`), or None.  The chat's registration is the same one (the registry identity did not change), so
    the note only says what the chat already holds:  its letter, where it is registered and its words.  Its touch is
    due at once, so the assigner is asked at the chat's next event whether that is still so.  Anything that is not
    a letter and a fleet location adopts nothing, and an adapter that raises has nothing to adopt."""
    if spec.retired_note is None:
        return None
    try:
        old = spec.retired_note(env, sid)
    except Exception:  # noqa: BLE001 - the retired client's file;  a surprise adopts nothing
        return None
    if not isinstance(old, Mapping):
        return None
    label, location = old.get("label"), old.get("location") or where
    if not isinstance(label, str) or not LABEL_RE.fullmatch(label) or location not in LOCATIONS:
        return None
    title = clean_title(old.get("title"))
    note = {
        "session_id": sid,
        "platform": spec.platform,
        "state": "open",
        "label": label,
        "labels": [label],
        "location": location,
        "title": title,
        "titled": bool(title),
        "touched_at": 0,
        "updated_at": _seconds(old.get("seen")),
    }
    # The placeholder carries the note's own generation, so the note is built first and the
    # placeholder is written into it afterwards.
    note["placeholder"] = compose_note(note, label, "")
    return note


def upgraded_note(note: Mapping[str, Any], platform: str) -> dict[str, Any] | None:
    """A note the retired per-seat client wrote, in this client's shape, or None when it needs no change.

    Such a note names no `platform`, and keeps the letters the chat held before under `held_labels` (oldest first,
    its own last) and `prior_label`, where this client keeps them under `labels` (newest first).  The platform is the
    reader's:  a seat's retired client wrote for one platform only."""
    if not note or note.get("platform"):
        return None
    earlier = note.get("held_labels")
    order = [
        note.get("label"),
        note.get("prior_label"),
        *reversed(earlier if isinstance(earlier, list) else []),
        *(note.get("labels") if isinstance(note.get("labels"), list) else []),
    ]
    labels: list[str] = []
    for label in order:
        if isinstance(label, str) and LABEL_RE.fullmatch(label) and label not in labels:
            labels.append(label)
    out = {k: v for k, v in note.items() if k not in ("held_labels", "prior_label")}
    out.update(platform=platform, labels=labels[:8])
    return out


def _lettered_chats(
    env: Mapping[str, str],
    seat: str,
    platform: str,
    where: str,
    now: float,
    *,
    adopt: bool = False,
    rewrite: bool = True,
    floor: float = GONE_QUIET_SECONDS,
    limit: int = GONE_SCAN_NOTES,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """One scan of this host's notes for the platform and location:  (the lettered chats that were not reported
    gone,  the ones that were reported and still hold a letter,  the ones whose note still carries the mark of a
    title write the old retire path owed).  All three are the longest quiet first, so a chat that has waited
    longest is offered before one that has not waited at all.

    `floor` is how long a chat's hook must have been quiet before it is offered, and `limit` how many note files
    are read at all.  The scan is done once and shared:  a sweep that needs all three shapes pays for one pass.

    A floor says which chats a caller offers its work to first, and never that a chat is gone:  an idle chat is not
    gone (owner ruling AFC-1018, December 17, 2026).  The gone report scans with no floor and goes by the platform's
    own word that a chat is archived, whatever its quiet time is."""
    folder = os.path.dirname(note_path(env, seat, "stamp"))
    files: list[tuple[float, str]] = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                name = entry.name
                if not name.endswith(".json") or name.startswith("."):
                    continue
                try:
                    if entry.is_file(follow_symlinks=False):
                        files.append((entry.stat().st_mtime, name))
                except OSError:
                    continue
    except OSError:
        return {}, {}, {}
    files.sort(reverse=True)
    found: list[dict[str, Any]] = []
    for _, name in files[:limit]:
        path = os.path.join(folder, name)
        note = _read_json(path)
        try:
            sid = SI.check(name[: -len(".json")], "the session id")
        except ValueError:
            continue
        if note.get("session_id") != sid:
            continue
        if adopt:
            fresh = upgraded_note(note, platform)
            if fresh is not None:
                if rewrite:
                    _save_json(path, fresh)
                note = fresh
        if note.get("platform") != platform or note.get("location") != where:
            continue
        # A retired chat whose title write the old retire path could not make holds no letter any more, and the
        # mark says the write is still owed, so it is offered again until the mark is cleared;  the title itself
        # keeps its letter (AFC-1018).
        owing = bool(note.get("title_pending"))
        if not lettered(note) and not owing:
            continue
        seen = _seconds(note.get("updated_at"))
        label = note.get("label")
        if not isinstance(label, str) or not LABEL_RE.fullmatch(label):
            if not owing:
                continue
            label = ""
        if now - seen < floor:
            continue
        found.append(
            {
                "session_id": sid,
                "label": label,
                "seen": seen,
                "reported": bool(note.get("gone_at")),
                "owing": owing,
            }
        )
    found.sort(key=lambda row: (row["seen"], row["session_id"]))
    unreported = {
        row["session_id"]: row for row in found if not row["reported"] and not row["owing"]
    }
    already = {row["session_id"]: row for row in found if row["reported"] and not row["owing"]}
    owed = {row["session_id"]: row for row in found if row["owing"]}
    return unreported, already, owed


def quiet_chats(
    env: Mapping[str, str],
    seat: str,
    platform: str,
    where: str,
    now: float,
    *,
    adopt: bool = False,
    rewrite: bool = True,
    floor: float = GONE_QUIET_SECONDS,
    reported: bool = False,
) -> dict[str, dict[str, Any]]:
    """The seat's own letter notes for the platform and location that hold a letter, were not reported before
    (`gone_at`), and whose hook has not run for `floor` seconds (GONE_QUIET_SECONDS, an hour, by default), by session
    id, each with its letter and the time its hook last ran.  A chat whose hook ran more recently is left out.
    There is no upper bound on how long a chat has been quiet:  a chat is often archived days after its last prompt.
    The newest GONE_SCAN_NOTES note files are read, and the GONE_REPORT_IDS most recently quiet chats are answered, so
    the work is bounded however many notes a host has kept.

    No report names a chat for being quiet (owner ruling AFC-1018, December 17, 2026:  an idle chat is not gone, and
    keeps its letter pair and generation).  This is a listing alone:  the gone report goes by the platform's own word
    (`gone_chats`, `report_gone`).

    `floor` is how long a chat's hook must have been quiet before it is named:  a floor of zero names every chat of
    this host that holds a letter, which is what a platform that says which of its chats are archived needs (an
    archived chat is gone for good whatever its quiet time is).

    `reported` selects the other shape:  a chat whose note still holds a letter although it was already reported
    gone, which is what the retire path used to leave behind.  The assigner freed those letters when it closed the
    rows, so they are retired locally and never reported again.

    `adopt` is for the platform a seat's retired client wrote for:  a note of that client (no `platform`) is put in
    this client's shape where it lies (`upgraded_note`), so its chat can be named too.  Without `rewrite` it is only
    read that way and its file is left as it is (a dry run changes nothing)."""
    unreported, already, _ = _lettered_chats(
        env,
        seat,
        platform,
        where,
        now,
        adopt=adopt,
        rewrite=rewrite,
        floor=floor,
        limit=GONE_SCAN_NOTES if floor > 0 else GONE_SCAN_ALL,
    )
    rows = already if reported else unreported
    if floor > 0:
        # The quiet path:  the newest GONE_REPORT_IDS quiet chats.
        rows = dict(sorted(rows.items(), key=lambda kv: (-kv[1]["seen"], kv[0]))[:GONE_REPORT_IDS])
    return rows


def legacy_gone_chats(
    env: Mapping[str, str],
    seat: str,
    platform: str,
    where: str,
    now: float,
    *,
    adopt: bool = False,
    rewrite: bool = True,
) -> dict[str, dict[str, Any]]:
    """The chats of this host whose note still holds a letter although the chat was reported gone already:  the
    shape the retire path used to leave behind.  The assigner freed those letters when it closed the rows, so they
    are retired here and are never reported again."""
    return quiet_chats(
        env, seat, platform, where, now, adopt=adopt, rewrite=rewrite, floor=0, reported=True
    )


def gone_chats(
    spec: PlatformSpec,
    env: Mapping[str, str],
    seat: str,
    where: str,
    now: float,
    *,
    rewrite: bool = True,
) -> list[dict[str, Any]]:
    """The chats of this host the adapter says are gone for good (`gone_sessions`), the one longest quiet first.
    Only an id that was asked about counts, so an adapter can never name a chat that is not one of this host's own
    chats.  An adapter that raises is the caller's to catch.

    The adapter is asked about every chat of this host that holds a letter, and not only about the ones whose hook
    has been quiet for an hour:  a chat the platform says it has archived is gone for good whatever its quiet time is
    (a chat archived within the hour of its last hook is gone all the same), and the hour is the library's own guess,
    which is no evidence at all.  A chat the adapter does not name is not gone, quiet or not, so the hour never
    retires one on its own."""
    adopt = isinstance(spec.seat, str) and spec.seat == seat
    unreported, _, _ = _lettered_chats(
        env,
        seat,
        spec.platform,
        where,
        now,
        adopt=adopt,
        rewrite=rewrite,
        floor=0,
        limit=GONE_SCAN_ALL,
    )
    # The longest quiet chats go to the adapter, and only those:  the call is bounded, and the ones that are not
    # offered yet are offered once the ones before them are retired.
    candidates = dict(list(unreported.items())[:GONE_REPORT_IDS])
    return _named_gone(spec, env, candidates)


def _named_gone(
    spec: PlatformSpec, env: Mapping[str, str], candidates: Mapping[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """The candidates the platform says are gone for good (`gone_sessions`), the one longest quiet first.  Only an id
    that was asked about counts, so an adapter can never name a chat that is not one of this host's own chats.  An
    adapter that raises is the caller's to catch."""
    if spec.gone_sessions is None or not candidates:
        return []
    named = spec.gone_sessions(env, frozenset(candidates))
    gone = [
        candidates[sid] for sid in set(named or ()) if isinstance(sid, str) and sid in candidates
    ]
    gone.sort(key=lambda row: (row["seen"], row["session_id"]))
    return gone


def gone_chats_elsewhere(
    spec: PlatformSpec, env: Mapping[str, str], there: str, sent: object = ()
) -> tuple[list[dict[str, Any]], list[str]]:
    """(the chats that run at `there`, another location, that the adapter says are gone for good and that this host
    has not reported yet;  the ids it reported before that the adapter still names).

    This host holds no note of such a chat, so what it reported is kept in the report's stamp (`sent`), and a chat is
    named once.  One the adapter stops naming (it was unarchived) is forgotten, so it is named again if it goes
    again.  Only session ids count, sorted, so a report is the same whatever order the adapter answers in."""
    if spec.gone_elsewhere is None:
        return [], []
    named: list[str] = []
    for item in spec.gone_elsewhere(env, there) or ():
        try:
            sid = SI.check(item, "a gone session id")
        except ValueError:
            continue
        if sid not in named:
            named.append(sid)
    named.sort()
    listed = sent if isinstance(sent, (list, tuple)) else ()
    before = {sid for sid in listed if isinstance(sid, str)}
    kept = [sid for sid in named if sid in before]
    fresh = [{"session_id": sid, "label": ""} for sid in named if sid not in before]
    return fresh, kept


def _send_gone(
    spec: PlatformSpec,
    env: Mapping[str, str],
    seat: str,
    there: str,
    ids: list[str],
    transport: Transport | None,
) -> dict[str, Any]:
    """One `report-gone` call for one platform and location, answered as the registry side answers it.  Whatever
    goes wrong is an error answer."""
    argv = [
        "report-gone",
        "--platform",
        spec.platform,
        "--location",
        there,
        "--seat",
        seat,
        "--source",
        spec.source,
        "--gone=" + json.dumps(ids),
    ]
    try:
        return _registry_side(argv, env, transport, spec.call_timeout)
    except Exception as exc:  # noqa: BLE001 - a report never blocks a chat
        return {"error": "the registry call failed (%s)" % type(exc).__name__}


def _allowed(value: object) -> int:
    """How many chats the assigner said it would take, from a stamp or an answer, or 0."""
    return value if type(value) is int and value > 0 else 0


GONE_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,40}")


def gone_error(answer: Mapping[str, Any]) -> str:
    """What a failed gone report says of why, from allow-listed fields of the assigner's answer only:  an integer `status`
    in 100..599 and a `code` of the shape `[a-z][a-z0-9_]{0,40}`, or a fixed sentence.  The assigner's own message is
    never printed or returned:  it is text from another host, and nothing in a report needs it."""
    parts = []
    status = answer.get("status")
    if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599:
        parts.append("status %d" % status)
    code = answer.get("code")
    if isinstance(code, str) and GONE_CODE_RE.fullmatch(code):
        parts.append("code %s" % code)
    return (
        "the assigner did not take it (%s)" % ", ".join(parts)
        if parts
        else "the assigner did not take it"
    )


def _strings_in(value: object) -> list[str]:
    """The strings of a list the assigner answered, and nothing when the answer is not a list (a string would otherwise
    be read a character at a time)."""
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _platform_title(chat: Chat) -> str:
    """The title the platform shows for a chat the hook has no event for:  the platform's own store, or "".

    A store that cannot be read answers "":  the title is then left as it is."""
    try:
        return chat_name(chat.spec.stored_title({"session_id": chat.session_id}, chat.env))
    except Exception:  # noqa: BLE001 - a store that cannot be read leaves the title as it is
        return ""


def _retire(chat: Chat, note: dict[str, Any], now: float) -> dict[str, Any]:
    """The note of a chat whose registration the Operator closed:  it holds no letter any more, and the title the
    platform shows keeps the letter it carried.

    The letter goes back to the assigner:  the note keeps the letters the chat held (`labels`) and the mark that
    says the chat was reported gone (`gone_at`), so its history is not lost and the chat is not named again.  The
    state is the one a closed registration carries (`closed`), so the repair pass leaves the chat alone instead of
    lettering it again, and a chat that is alive after all asks the assigner again on its next prompt (`on_prompt`)
    and takes a letter once more.

    The title is not written (owner ruling AFC-1018, December 17, 2026:  "we don't need ever strip now that we have
    generation number in there").  A platform title that still carries the old letter is the desired end state:  the
    generation in the prefix ("AA.4.S: ") is never issued twice, so a chat that takes the letter later shows another
    identity and the two are never confused.  The note keeps `want` and `shown`, the lettered title the chat last
    showed, so a title that does lose its letter is put back from the note's own history (`_restore_retired`).

    No title write is pending:  the mark the retire path used to leave when it could not take the letter off
    (`title_pending`) is cleared here, and nothing sets one again."""
    held_labels = held(note)
    retired = dict(
        note,
        state="closed",
        label="",
        labels=list(held_labels),
        gone_at=now,
        touched_at=0,
    )
    retired["pending"] = False
    retired.pop("title_pending", None)
    return retired


def report_gone(
    spec: PlatformSpec,
    env: Mapping[str, str],
    seat: str,
    where: str,
    *,
    now: float,
    transport: Transport | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Tell the assigner which of this host's chats are gone for good, in ONE `report-gone` call for the platform, at
    most once per GONE_REPORT_SECONDS (the stamp beside the notes;  `force` sends whatever the stamp says).

    Answers what happened:  `skipped` with the reason nothing was looked for, else `gone` (the chats named) with
    `closed` (the session ids whose rows the assigner closed now) or `error`.  The stamp is written before anything
    else, so a report that fails, or a hook killed inside it, is tried again after the window and never on every
    start.  The assigner refuses a report that would close more than its share of the location's live rows and says
    how many it would take (`allowed_now`):  the stamp keeps that number, and the next report names no more than that.

    A chat the report named is marked in its note (`gone_at`) once the assigner has answered, whether its row was
    closed now or was closed already, so it is not named again.  A note that still carries the mark of a title write
    the old retire path owed (`title_pending`) is settled on every sweep:  the mark is cleared and nothing is written
    to the title.  The chat is retired locally:  its note holds no letter any more (the state of a closed
    registration, `closed`) and its title keeps the letter it carried (AFC-1018:  the generation in the prefix is
    never issued twice, so the chat that takes the letter later never shows the same identity).  A chat that is
    alive after all asks the assigner again on its next prompt and takes a letter once more.  A refused or failed
    report changes no note."""
    if spec.gone_sessions is None or not seat or where not in LOCATIONS:
        return {"skipped": "this platform names no gone chats on this host"}
    adopt = isinstance(spec.seat, str) and spec.seat == seat
    # One scan of this host's notes:  the lettered chats a report may name, the ones an earlier retire path left
    # behind, and the ones whose note still carries the old retire path's mark.  A sweep that needs all three
    # shapes pays for one pass.
    candidates, already, owed = _lettered_chats(
        env,
        seat,
        spec.platform,
        where,
        now,
        adopt=adopt,
        rewrite=True,
        floor=0,
        limit=GONE_SCAN_ALL,
    )
    retired: list[str] = []
    # The notes an earlier retire path left behind are retired here, and no report is made for them:  the assigner
    # freed those letters when it closed the rows.  A note that still carries the mark of a title write the old
    # retire path owed is settled here too, and its title keeps its letter (AFC-1018).  Both run on every sweep,
    # so a freed letter is released at once and the mark does not wait for the report to be due.
    # The batch is bounded, and each class has its own bound:  a note that keeps failing cannot starve the release
    # of a letter, and a backlog of letters cannot starve the settling of the marks.  The rest wait for the next
    # sweep, so a backlog never holds the hook path.
    batch = list(already.values())[:GONE_REPORT_IDS] + list(owed.values())[:GONE_REPORT_IDS]
    for row in batch:
        chat = Chat(spec, env, where, row["session_id"], now=now, transport=transport, seat=seat)
        note = chat.read()
        # The note has to be the one the scan saw:  a chat that ran since then is in use, not gone.
        if (lettered(note) or note.get("title_pending")) and _seconds(
            note.get("updated_at")
        ) == row["seen"]:
            chat.write(_retire(chat, note, now))
            retired.append(row["session_id"])
    path = gone_stamp_path(env, seat, spec.platform, where)
    stamp = _read_json(path)
    if not force and "at" in stamp and 0 <= now - _seconds(stamp["at"]) < GONE_REPORT_SECONDS:
        # Not due:  no report is made, and nothing else is scanned.
        return {"skipped": "not due", "retired": sorted(retired)}
    limit = _allowed(stamp.get("allowed"))
    if not _save_json(path, {"at": now, **({"allowed": limit} if limit else {})}):
        # No stamp, no throttle:  nothing is sent.
        return {"skipped": "the stamp could not be saved", "retired": sorted(retired)}
    # Only the longest quiet chats of this host go to the adapter:  the call is bounded, and the ones that are not
    # offered yet are offered once the ones before them are retired.
    offered = dict(list(candidates.items())[:GONE_REPORT_IDS])
    gone = _named_gone(spec, env, offered)[: limit or GONE_REPORT_IDS]
    if not gone:
        _save_json(path, {"at": now})
        return {"gone": [], "retired": sorted(retired)}
    answer = _send_gone(spec, env, seat, where, [row["session_id"] for row in gone], transport)
    if "error" in answer:
        if answer.get("code") == "gone_share_exceeded":
            _save_json(path, {"at": now, "allowed": max(1, _allowed(answer.get("allowed_now")))})
        return {"gone": gone, "error": gone_error(answer), "retired": sorted(retired)}
    _save_json(path, {"at": now})
    closed = _strings_in(answer.get("gone"))
    kept = set(_strings_in(answer.get("kept")))
    for row in gone:
        if row["session_id"] in kept:
            continue  # the assigner left it open (its hook ran lately):  it is offered again on a later report
        chat = Chat(spec, env, where, row["session_id"], now=now, transport=transport, seat=seat)
        note = chat.read()
        if lettered(note) and _seconds(note.get("updated_at")) == row["seen"]:
            chat.write(_retire(chat, note, now))
            retired.append(row["session_id"])
    return {"gone": gone, "closed": closed, "kept": sorted(kept), "retired": sorted(retired)}


def report_gone_elsewhere(
    spec: PlatformSpec,
    env: Mapping[str, str],
    seat: str,
    there: str,
    *,
    now: float,
    transport: Transport | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Tell the assigner which chats that run at `there`, a location other than this host's, are gone for good
    (`gone_elsewhere`:  a platform's app on this host can run, and archive, chats on another one).  ONE `report-gone`
    call for the platform and that location, with its own stamp and window, and the same rules as `report_gone`:
    the stamp first, a refusal's `allowed_now` kept for the next report, and no error ever raised into a chat.

    The assigner closes only rows that are open at `there` under an id the report names, so an id it does not hold
    open (the chat's own end already closed it, or its hook never registered it) costs nothing.  This host has no
    note to mark, so the ids a report was answered for are kept in the stamp (`sent`) and not named again while the
    adapter still names them."""
    if spec.gone_elsewhere is None or not seat or there not in LOCATIONS:
        return {"skipped": "this platform names no gone chats at that location"}
    path = gone_stamp_path(env, seat, spec.platform, there)
    stamp = _read_json(path)
    if not force and "at" in stamp and 0 <= now - _seconds(stamp["at"]) < GONE_REPORT_SECONDS:
        return {"skipped": "not due"}
    limit = _allowed(stamp.get("allowed"))
    sent = stamp.get("sent")

    def save(sent_now: object, allowed: int = 0) -> bool:
        listed = sent_now if isinstance(sent_now, list) else []
        kept = [sid for sid in listed if isinstance(sid, str)]
        body: dict[str, Any] = {"at": now, "sent": kept[-GONE_SENT_IDS:]}
        if allowed:
            body["allowed"] = allowed
        return _save_json(path, body)

    if not save(sent, limit):
        return {"skipped": "the stamp could not be saved"}
    fresh, kept = gone_chats_elsewhere(spec, env, there, sent)
    fresh = fresh[: limit or GONE_REPORT_IDS]
    if not fresh:
        save(kept)
        return {"gone": []}
    ids = [row["session_id"] for row in fresh]
    answer = _send_gone(spec, env, seat, there, ids, transport)
    if "error" in answer:
        refused = answer.get("code") == "gone_share_exceeded"
        save(kept, max(1, _allowed(answer.get("allowed_now"))) if refused else 0)
        return {"gone": fresh, "error": gone_error(answer)}
    # A chat the assigner left open because its hook ran lately is not remembered as sent:  it is offered again.
    in_use = set(_strings_in(answer.get("kept")))
    save(kept + [sid for sid in ids if sid not in in_use])
    closed = _strings_in(answer.get("gone"))
    labels = answer.get("labels")
    for row in fresh:
        label = labels.get(row["session_id"]) if isinstance(labels, Mapping) else ""
        row["label"] = label if isinstance(label, str) and LABEL_RE.fullmatch(label) else ""
    return {"gone": fresh, "closed": closed, "kept": sorted(in_use)}


def _claim(path: str, ttl: float) -> bool:
    """Take a claim file with an exclusive create, so two processes never both hold it.  A claim older than `ttl`
    seconds (by the file's own time) is a holder that died:  it is removed and taken once more.  False when the
    claim is held, or cannot be made."""
    for _attempt in range(2):
        try:
            folder = os.path.dirname(path)
            if _folder_is_link(folder):
                return False
            os.makedirs(folder, mode=0o700, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            try:
                age = time.time() - os.stat(path).st_mtime
            except OSError:
                continue  # released meanwhile:  try once more
            if 0 <= age < ttl:
                return False
            try:
                os.unlink(path)
            except OSError:
                return False
            continue
        except OSError:
            return False
        os.close(fd)
        return True
    return False


def _release(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _restore_letter(chat: Chat, note: Mapping[str, Any], data: Mapping[str, Any]) -> bool:
    """Put the letter a chat holds back on the title the platform shows, with no registry call.

    A chat that holds a letter is not replayed:  a replay registers the chat again, and a letter the registry has
    since retired would be handed out a second time (AFC-858).  The letter is in the note, so the title is rebuilt
    from the note's own label and the words the chat already carries, and the platform's own writer puts it back.
    Only the letter is restored:  the owner's words stay as they are.

    A chat that shows no words at all is titled with the title the note wanted ("WW: New Chat"), because that is
    the one the fleet already asked for and never got.

    The words under the letter are English, as every title this fleet writes is:  a name the app put there in
    another script is not adopted, and the letter goes back over the chat's own English words instead.

    A writer that refuses the title (a name a person chose, or a chat with no descriptive name yet) leaves the
    chat as it is:  the restore says so, the note keeps the pending stamp for a later retry, and the pass does
    not count the chat as repaired."""
    spec = chat.spec
    if spec.title_writer is None:
        return False  # a row with no writer cannot change the record the app shows
    current = chat_name(spec.current_title(data, chat.env))
    if not letter_lost(note, current):
        return False
    label = _label(note)
    words = bare(current, held(note))
    topic = "" if words == PLACEHOLDER else lettered_topic(words)
    if not topic:
        # A name in another script is not a topic this chat holds (the words under a letter are English),
        # so the name the platform put there is never adopted:  the letter goes back over the words the
        # chat has of its own, the title it wanted, or the placeholder it was given.
        want = str(note.get("want") or "")
        topic = lettered_topic(bare(str(note.get("title") or ""), held(note))) or lettered_topic(
            bare(want, held(note))
        )
    title = compose_note(note, label, topic)
    if title == current:
        return False
    if note.get("pending") and str(note.get("want") or "") == title:
        if chat.now < _seconds(note.get("retry_at")):
            return False  # the writer refused this title already:  a later prompt tries it again
    work = dict(note)
    present(chat, work, title, current, data, "repair", settable=False)
    chat.write(work)
    if work.get("pending"):
        # The writer refused:  the letter is not back on the chat, so the pass does not count it as
        # repaired.  The note keeps the pending stamp, so a later prompt tries the title again.
        return False
    return True


def retired_prefix(note: Mapping[str, Any]) -> str:
    """The identity a retired chat's title carries ("" when the note is not a retired chat's):  the last letter the
    chat held, with the generation and the host its note holds, read from the note's own history (`labels` keeps the
    newest first) and from no registry.  A retired chat is a closed note that keeps a letter history and a
    generation;  a closed note without them is no retired chat, and the repair pass treats it as it treats any
    other closed note (`repair_unlettered`)."""
    labels = note.get("labels")
    generation = note.get("generation")
    if note.get("state") != "closed" or not isinstance(labels, list):
        return ""
    if type(generation) is not int or generation < 1:
        return ""  # without the generation the identity is not whole:  the chat is replayed, not restored
    for label in labels:
        if isinstance(label, str) and LABEL_RE.fullmatch(label):
            return label_prefix(label, generation, note.get("location"))
    return ""


def _restore_retired(chat: Chat, note: Mapping[str, Any], data: Mapping[str, Any]) -> bool:
    """Put the letter a RETIRED chat held back on the title the platform shows, with no registry call (owner ruling
    AFC-1018, December 17, 2026:  a chat never loses its letter).

    A retired chat is never replayed:  a replay registers the chat again, and that would take a letter from the pool
    for a chat that may be long over.  The identity the chat last showed is in its own note (`retired_prefix`), so
    the title is rebuilt from it and the words the chat carries, and the platform's own writer puts it back.

    The words come from the title the platform shows now, with the chat's own letters and the no-letter mark taken
    off (`bare`, so an acronym stays);  another chat's whole identity on the title comes off as well.  A title that
    shows no words, or a name in another script, takes the words the note keeps of its own.  A title that already
    carries the chat's whole identity is left as it is.

    A writer that refuses the title leaves the chat as it is:  the restore says so, and the pass does not count
    the chat as repaired."""
    spec = chat.spec
    if spec.title_writer is None:
        return False  # a row with no writer cannot change the record the app shows
    prefix = retired_prefix(note)
    if not prefix:
        return False
    current = chat_name(spec.current_title(data, chat.env))
    if current.startswith(prefix):
        return False
    held_labels = held(note)
    words = bare(current, held_labels)
    if words == current and prefix_has_host(title_prefix(current)):
        # Another chat's whole identity is on the title:  any letter prefix comes off.
        words = bare(current)
    topic = "" if words == PLACEHOLDER else lettered_topic(words)
    if not topic:
        topic = lettered_topic(bare(str(note.get("title") or ""), held_labels)) or lettered_topic(
            bare(str(note.get("want") or ""), held_labels)
        )
    work = dict(note)
    present(chat, work, prefix + (topic or PLACEHOLDER), current, data, "repair", settable=False)
    chat.write(work)
    if work.get("pending"):
        # The writer refused:  the letter is not back on the chat, so the pass does not count it as
        # repaired.  The note keeps the stamp and the title it wanted, and a prompt of the chat asks the
        # assigner again and puts a lettered title on it (`on_prompt`).
        return False
    return True


def repair_unlettered(
    spec: PlatformSpec,
    env: Mapping[str, str],
    seat: str,
    where: str,
    *,
    now: float,
    transport: Transport | None = None,
    force: bool = False,
    backfill: bool = False,
) -> dict[str, Any]:
    """Replay the start of each of this host's chats that still shows the "??: " placeholder, at most once per
    REPAIR_SWEEP_SECONDS (the stamp beside the notes;  `force` repairs whatever the stamp says).  `backfill`
    runs the same pass over the adapter's windowless listing (`backfill_sessions`, `repair --backfill`),
    under its own stamp, so the drain of old letterless chats never delays or throttles a windowed one.  The stamp is
    written before anything else, so a pass that fails, or a hook killed inside it, is tried again after the
    window and never on every start.  A finished pass also leaves its outcome beside the time (chats found,
    replayed and lettered, and each replay that failed with its session id and exception type - or the
    listing's error):  a stamp with no outcome is a pass that never finished, which a host check can tell from a
    healthy quiet window.  The stamp is read and written under a short lock (`_claim`), so two runs set off in the
    same moment never both make a pass.  A listed id that is not a well-formed session id is dropped (it would
    name a note path), a candidate the hook itself would refuse (`in_scope`), or whose note says closed or
    mismatch, is left alone (a retired chat's title is put back instead:  see below), and a pass starts no new
    replay once REPAIR_PASS_SECONDS have gone by.

    A repair is the chat's own start flow on the resume payload the adapter makes for it:  a chat the assigner
    still knows resumes the letter it holds (nothing re-allocates), and one it does not know registers again.  A
    chat whose note already holds a letter is never replayed, even when the app's own record still shows "??: "
    (a row with no title writer cannot change that record):  replaying it every pass would keep a dormant chat
    "seen" and out of the Eavesdropper's stale sweep, so its own next prompt titles it instead.  A chat whose
    title lost its letter is not replayed either, but it is repaired:  a platform with a title writer puts the
    letter the note holds back on the title, with no registry call, so a letter the registry has since retired is
    never handed out a second time.  A retired chat (a closed note that keeps a letter history and a generation)
    is never replayed either, whatever pass lists it:  its lettered title is rebuilt from the note's own history
    (`retired_prefix`) and put back with no registry call (`_restore_retired`), so the chat keeps the letter it
    last showed (AFC-1018).  What the repaired chats' starts print goes nowhere, and one pass replays at
    most REPAIR_MAX_CHATS.  A chat whose letter was restored is not a replay:  it is counted as lettered, not as
    asked."""
    if (
        spec.chat_payload is None
        or not seat
        or where not in LOCATIONS
        or (spec.backfill_sessions is None if backfill else spec.unlettered_sessions is None)
    ):
        return {"skipped": "this platform names no unlettered chats on this host"}
    path = repair_stamp_path(env, seat, spec.platform, where, kind="backfill" if backfill else "")
    lock = path + ".lock"
    if not _claim(lock, REPAIR_LOCK_SECONDS):
        return {"skipped": "another pass holds the stamp"}
    try:
        stamp = _read_json(path)
        if not force and "at" in stamp and 0 <= now - _seconds(stamp["at"]) < REPAIR_SWEEP_SECONDS:
            return {"skipped": "not due"}
        if not _save_json(path, {"at": now}):
            # No stamp, no throttle:  nothing is replayed.  recorded=False:  the verb's caller hears it on stderr.
            return {"skipped": "the stamp could not be saved", "recorded": False}
    finally:
        _release(lock)
    try:
        found = []
        listing = spec.backfill_sessions if backfill else spec.unlettered_sessions
        for item in listing(env) or []:
            try:
                sid = SI.check(_text(item), "a listed session id")
            except ValueError:
                continue  # a store's id that is no session id never becomes a note path
            if sid not in found:
                found.append(sid)
    except Exception:  # noqa: BLE001 - a repair never blocks a chat, whatever an adapter or the host does
        outcome = {"error": "the adapter could not list them"}
        recorded = _record_outcome(path, now, outcome)
        if not recorded:
            # One retry:  an unsaved outcome reads as a pass that never finished.
            recorded = _record_outcome(path, now, outcome)
        return {"skipped": "the adapter could not list them", "recorded": recorded}
    home = str(env.get("HOME") or os.path.expanduser("~"))
    started = time.monotonic()
    asked: list[str] = []
    repaired: list[str] = []
    failures: list[dict[str, str]] = []
    for sid in found:
        if len(asked) >= REPAIR_MAX_CHATS:
            continue
        if time.monotonic() - started >= REPAIR_PASS_SECONDS:
            break  # the rest wait for the next pass:  no chat's start may stretch for the others
        try:
            payload = dict(spec.chat_payload(sid))
            sid = _text(payload.get("session_id")) or sid
            if not in_scope(spec, env, payload):
                continue  # what the hook itself would refuse (headless, another launcher's, a bare sub-agent)
            sid = SI.check(sid, "a listed session id")
            chat = Chat(spec, env, where, sid, now=now, transport=transport, seat=seat)
            held_note = chat.read()
            if retired_prefix(held_note):
                # A retired chat whose title lost its identity (the listing names it for that):  the lettered
                # title is rebuilt from the note's own history, with no registry call.  A replay would register
                # the chat again and take a letter from the pool for a chat that may be long over (AFC-1018).
                if _restore_retired(chat, held_note, payload):
                    repaired.append(sid)
                continue
            if held_note.get("state") in ("closed", "mismatch") and not backfill:
                continue  # a settled no-letter state:  replaying it would re-register it every pass.
                # The backfill drain is the exception on purpose (AFC-1009):  its whole job is the chats a
                # windowed pass may never touch again — the ones whose no-letter state settled before the
                # owner ruled every chat carries its letter — and its own stamp, the retry window and the
                # sweep are what bound the re-registering it does.
            if lettered(held_note):
                # It holds a letter:  a replay would only mark a dormant chat seen again, and a second
                # registration would hand out a letter the registry may have retired.  A title that lost the
                # letter is a different matter:  the platform can write titles, so the letter the note holds
                # goes back where it was, with no registry call at all.
                if not _restore_letter(chat, held_note, payload):
                    continue
                # The letter is back on the title:  no start was replayed, so this chat is not a replay,
                # and the pass says so instead of counting it as one.
                repaired.append(sid)
                continue
            else:
                on_start(chat, payload, Out(io.StringIO(), spec, ""), home)
        except Exception as exc:  # noqa: BLE001 - one chat's repair never stops the pass, or any chat
            failures.append({"sid": sid, "error": type(exc).__name__})
            continue
        asked.append(sid)
        try:
            if lettered(chat.read()):
                repaired.append(sid)
        except Exception:  # noqa: BLE001 - the note read is a report detail only
            pass
    outcome = {
        "found": len(found),
        "asked": len(asked),
        "repaired": len(repaired),
        "failed": len(failures),
        "failures": failures,
    }
    recorded = _record_outcome(path, now, outcome)
    if not recorded:
        # One retry with a bare marker:  an unsaved outcome must not read as a pass that never finished.
        recorded = _record_outcome(path, now, {"error": "the outcome could not be saved"})
    return {"asked": asked, "repaired": repaired, "failures": failures, "recorded": recorded}


def _reconcile_answer(
    env: Mapping[str, str], spec: PlatformSpec, where: str, sid: str, timeout: int = 0
) -> dict[str, Any]:
    """What the assigner says about one chat:  whether it still holds a registration,  and which record it is.

    The question is asked about the CHAT,  by the chat's own identity,  and never by the letter string:  the chat
    that legitimately holds a letter is the one the answer is about,  so a letter that has been given to another
    chat can never make this one look like the holder.

    A chat the assigner holds no registration for is answered `registered: False`:  nothing backs the letter in
    its title.  A call that was not answered at all is an error,  and an error is no answer:  the caller leaves
    the title alone.

    `generation` is the generation of the letter the assigner says this record holds now,  or None when its answer
    names none (a record whose letter was released,  or an assigner from before the field).  A pair can be live
    under several chats at once (concurrent generations, AFC-925),  so the letter alone names no one chat:  the
    letter with its generation does."""
    identity = {"platform": spec.platform, "location": where, "scope": SCOPE, "session_id": sid}
    answer = _call_api(env, "held", identity, timeout=timeout)
    if "error" in answer:
        if answer.get("code") == "not_registered" or _NOT_REGISTERED_MARK in str(
            answer.get("error") or ""
        ):
            return {"registered": False, "record_id": "", "letters": []}
        return {"error": str(answer.get("error") or "the assigner did not answer")}
    record_id = str(answer.get("record_id") or "")
    if not record_id:
        return {"error": "the assigner named no record"}
    raw = answer.get("letters")
    raw_letters = _strings_in(raw)
    letters = [text for text in raw_letters if LABEL_RE.fullmatch(text)]
    label = str(answer.get("label") or "")
    if LABEL_RE.fullmatch(label) and label not in letters:
        letters.insert(0, label)
    # The label the assigner answers with is the letter this chat holds NOW:  the newest generation it ever
    # held.  It is not the letter the chat's note remembers,  which may be behind a relabel.
    #
    # Only the assigner's own label is authoritative.  A label that is missing,  or that does not look like one,
    # is no label at all:  the pass must never pick a letter out of the history on its own,  for the history is the
    # record's own past and the letter it holds now is the only one the answer is about.  Asking about any other
    # letter asks about another chat's,  and the answer would retire this one for a prefix that is not its own.
    authoritative = label if LABEL_RE.fullmatch(label) else ""
    # The assigner says this chat holds no letter at all:  its answer carries no letter and no label of its own.
    # That is positive evidence,  and the prefix the title carries belongs to nobody.
    holds_no_letter = isinstance(raw, list) and not raw_letters and not authoritative
    # Only a whole, positive number is a generation:  anything else is no generation, never a number to ask with.
    generation = answer.get("generation")
    return {
        "registered": True,
        "record_id": record_id,
        "letters": letters,
        "label": authoritative,
        "holds_no_letter": holds_no_letter,
        "generation": generation if type(generation) is int and generation >= 1 else None,
    }


def _letter_holder(
    env: Mapping[str, str],
    spec: PlatformSpec,
    letter: str,
    timeout: int = 0,
    generation: int | None = None,
) -> tuple[str, str]:
    """The record that holds a letter now:  ("live", record id),  ("another-seat", "") when the letter is live
    under another seat,  ("not-live", "") when it is not live any more,  and ("unknown", "") when the assigner did
    not answer,  answered a shape this cannot read,  or answered about no one chat.

    The letter is asked about by its own string,  but only to learn WHICH record holds it:  the answer is
    compared with the record the chat itself is,  and a letter held by any other record is not this chat's.  A
    letter under another seat is refused with "forbidden" rather than named,  and that refusal is an answer:  the
    letter is live and it is not ours.

    With `generation` the question is about that letter and generation together,  which is one chat's issue and
    no other's.  Without it the answer can be `ambiguous`:  the pair is live under several chats at once.  That is
    a normal state since the assigner,  when every pair is live,  issues the next generation of the least-issued
    pair instead of refusing (AFC-925),  so two chats can hold one pair in two generations.  Ambiguity is not a
    release (AFC-1018):  the assigner has not said the letter is free,  only that it cannot name one holder,  so
    the answer is unknown and the caller changes nothing.  Reading it as not-live is what retired live chats and
    took their titles bare."""
    query: dict[str, Any] = {"platform": spec.platform, "letter": letter}
    asked = type(generation) is int and generation >= 1
    if asked:
        query["generation"] = generation
    answer = _call_api(env, "resolve", query, timeout=timeout)
    if "error" in answer:
        if str(answer.get("error") or "") == "forbidden":
            return ("another-seat", "")
        return ("unknown", "")
    ambiguous = answer.get("ambiguous")
    if ambiguous is True or (type(ambiguous) is int and ambiguous == 1):
        # Several live holders and no generation asked:  the answer is about no one chat.  The assigner writes
        # the flag as a boolean;  the integer is taken the same way,  so no shape of it is ever read as not-live.
        return ("unknown", "")
    if answer.get("found") is False:
        return ("not-live", "")
    record_id = str(answer.get("record_id") or "")
    if not record_id or answer.get("found") is not True:
        return ("unknown", "")
    if asked and type(answer.get("generation")) is int and answer["generation"] != generation:
        # The answer is about another generation:  it is not about the issue asked for.
        return ("unknown", "")
    return ("live", record_id)


def _walk_from(
    rows: list[dict[str, Any]], cursor: str, limit: int
) -> tuple[list[dict[str, Any]], str]:
    """The next `limit` rows to examine,  starting just after the cursor's row,  and the cursor to leave behind.

    The pass walks the list round.  A chat whose letter is still live takes no write and keeps its place in the
    order,  so a fixed slice would offer the same chats for ever,  and a chat behind them would never be examined
    at all.  Starting after the last chat examined moves the walk on,  and a list shorter than the limit wraps back
    to its beginning.

    A cursor that names no row in the list (the chat is gone,  or the list has changed under it) starts the walk at
    the beginning."""
    ids = [str(row.get("session_id") or "") for row in rows]
    start = 0
    if cursor and cursor in ids:
        start = ids.index(cursor) + 1
    walked = rows[start:] + rows[:start]
    batch = walked[:limit]
    following = str(batch[-1].get("session_id") or "") if batch else cursor
    return batch, following


def reconcile_letters(
    spec: PlatformSpec,
    env: Mapping[str, str],
    seat: str,
    where: str,
    *,
    now: float,
    transport: Transport | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Settle the note of a chat whose letter the assigner no longer holds (AFC-898).

    The retire path covers a chat the PLATFORM says is gone for good.  It does not cover a chat whose
    registration the assigner's own stale sweep closed:  that chat never enters the gone path,  so its note went
    on holding a letter the registry had already freed.

    This pass asks the assigner about each of this host's lettered chats,  by the chat's own identity,  and
    retires the ones the assigner no longer holds:  the note holds no letter any more,  and the title KEEPS the
    letter it carries (AFC-1018:  a chat never loses its letter;  the generation in the prefix is never issued
    twice,  so the chat that takes the letter later never shows the same identity).  A note is settled only on the
    assigner's positive word about THAT chat's pair and generation:  an ambiguous answer (the pair is live under
    several chats at once),  an error,  a timeout or a shape this cannot read leaves the note and the title
    exactly as they are (AFC-1018:  ambiguity is not a release).  It is read-only against the registry:  it
    changes no row,  issues no letter and retires no letter there,  and it only ever writes the chat's OWN note.

    The rules it holds to:

    - a chat whose letter is still live is left completely alone,  and so is the chat that legitimately holds a
      reused letter:  the question is asked about the chat,  and the letter's holder is compared by record;
    - the letter is asked about with its generation,  the one the assigner says the chat holds now,  so the
      answer is about that chat alone:  a pair several chats hold at once is about none of them,  and an answer
      that names no one chat is no answer (`_letter_holder`);
    - a title is left exactly as it is:  the pass writes the chat's note and never its title (AFC-1018);
    - a chat that ran since the scan is left alone (it is in use,  not stale);
    - an assigner that did not answer,  or answered about the wrong chat,  changes nothing:  an unanswered
      question is never a "retire".

    The pass is throttled by its own stamp beside the notes,  and one pass asks about at most
    RECONCILE_MAX_CHATS chats,  the quietest first.  It walks that list round from a cursor it keeps in its own
    stamp,  so a chat that is always live cannot hold the same chats from being offered for ever."""
    if spec.title_writer is None or not seat or where not in LOCATIONS:
        return {"skipped": "this platform writes no title, or this host names no location"}
    adopt = isinstance(spec.seat, str) and spec.seat == seat
    path = reconcile_stamp_path(env, seat, spec.platform, where)
    lock = path + ".lock"
    if not _claim(lock, REPAIR_LOCK_SECONDS):
        return {"skipped": "another pass holds the stamp"}
    try:
        stamp = _read_json(path)
        if (
            not force
            and "at" in stamp
            and 0 <= now - _seconds(stamp["at"]) < RECONCILE_SWEEP_SECONDS
        ):
            return {"skipped": "not due"}
        if not _save_json(path, {"at": now}):
            return {"skipped": "the stamp could not be saved", "recorded": False}
    finally:
        _release(lock)
    candidates, _, owed = _lettered_chats(
        env,
        seat,
        spec.platform,
        where,
        now,
        adopt=adopt,
        rewrite=True,
        floor=GONE_QUIET_SECONDS,
        limit=GONE_SCAN_ALL,
    )
    # The cursors are this pass's own,  in its own stamp:  where it stopped last time,  for the chats it asks
    # about and for the notes that still carry the mark of an owed title write.  A chat that is always live takes
    # no write and keeps its place in the order,  so a fixed slice would offer the same chats for ever and a chat
    # behind them would never be examined.
    outcome_state = stamp.get("outcome") if isinstance(stamp.get("outcome"), dict) else {}
    cursor = str(outcome_state.get("cursor") or "")
    owed_cursor = str(outcome_state.get("owed_cursor") or "")
    batch, following = _walk_from(list(candidates.values()), cursor, RECONCILE_MAX_CHATS)
    owed_batch, owed_following = _walk_from(list(owed.values()), owed_cursor, RECONCILE_MAX_CHATS)
    asked = 0
    retired: list[str] = []
    failures: list[dict[str, str]] = []
    for row in batch:
        sid = row["session_id"]
        # One chat's failure never stops the pass:  the rest of the host's chats are still worth retiring,  and
        # the failure is recorded with its session id and the exception's type,  never with anything it carries.
        try:
            chat = Chat(spec, env, where, sid, now=now, transport=transport, seat=seat)
            note = chat.read()
            if not lettered(note):
                continue
            label = str(note.get("label") or "")
            if not LABEL_RE.fullmatch(label):
                continue
            if _seconds(note.get("updated_at")) != row["seen"]:
                continue  # the chat ran since the scan:  it is in use,  not stale
            current_title = _platform_title(chat)
            source = current_title or str(note.get("shown") or "")
            if not source or bare(source, held(note)) == source:
                continue  # the title carries no letter of its own:  the pass asks only about a lettered title
            asked += 1
            held_answer = _reconcile_answer(env, spec, where, sid)
            if "error" in held_answer:
                continue  # no answer:  the note is left as it is
            if not held_answer["registered"]:
                # The assigner holds no registration for this chat:  the letter in its note is nobody's.
                if chat.write(_retire(chat, note, now)):
                    retired.append(sid)
                continue
            # The letter to ask about is the one the REGISTRY says this chat holds,  not the one the note
            # remembers:  a chat the registry relabelled in place holds its new letter,  and the note's old label
            # is simply behind.  Asking about the note's label would retire an alive chat whose note is merely
            # behind its own title.
            current = str(held_answer.get("label") or "")
            if not LABEL_RE.fullmatch(current):
                if held_answer.get("holds_no_letter"):
                    # The registry holds this chat and no letter for it:  the letter in its note is nobody's.
                    if chat.write(_retire(chat, note, now)):
                        retired.append(sid)
                # Otherwise the assigner named no letter this pass can trust:  no evidence,  no change.
                continue
            # The letter is asked about with the generation the assigner says this chat holds now,  so the answer
            # is about this chat's own issue and about no other holder of the pair (AFC-925, AFC-1018).  An
            # answer that names no generation holds none for this chat:  the generation the chat's own note keeps
            # is then the one to ask about,  when the note remembers the same letter.
            generation = held_answer.get("generation")
            if generation is None and current == label:
                generation = note.get("generation")
            state, record_id = _letter_holder(env, spec, current, generation=generation)
            if state == "unknown":
                continue  # no answer about this chat's letter:  no evidence,  no change
            if state == "live" and record_id == held_answer["record_id"]:
                continue  # the chat still holds its letter
            # The letter is not this chat's:  it is not live,  or it is live under another record.
            if chat.write(_retire(chat, note, now)):
                retired.append(sid)
        except Exception as exc:  # noqa: BLE001 - one chat's failure never stops the pass
            failures.append({"sid": sid, "error": type(exc).__name__})
            continue
    # The chats whose note still owes a title write (the mark the old retire path left when it could not take the
    # letter off).  The pass clears the mark here,  so it does not wait for the gone sweep to notice it,  and the
    # title keeps its letter (AFC-1018).  No assigner call is made for these:  their registration is closed
    # already,  and nothing is owed on the title.
    for row in owed_batch:
        sid = row["session_id"]
        try:
            chat = Chat(spec, env, where, sid, now=now, transport=transport, seat=seat)
            note = chat.read()
            if not note.get("title_pending"):
                continue
            if _seconds(note.get("updated_at")) != row["seen"]:
                continue  # the chat ran since the scan:  it is in use,  not stale
            # A mark that is cleared is a retire,  and it is counted as one:  the callers read this list,  and a
            # note settled without being in it would be invisible.
            if chat.write(_retire(chat, note, now)):
                retired.append(sid)
        except Exception as exc:  # noqa: BLE001 - one chat's failure never stops the pass
            failures.append({"sid": sid, "error": type(exc).__name__})
            continue
    recorded = _record_outcome(
        path,
        now,
        {
            "asked": asked,
            "retired": len(retired),
            "failed": len(failures),
            "cursor": following,
            "owed_cursor": owed_following,
        },
    )
    if not recorded:
        recorded = _record_outcome(
            path,
            now,
            {
                "error": "the outcome could not be saved",
                "cursor": following,
                "owed_cursor": owed_following,
            },
        )
    return {
        "asked": asked,
        "retired": sorted(retired),
        "failures": failures,
        "cursor": following,
        "recorded": recorded,
    }


def repair_main(
    argv: list[str],
    env: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    *,
    now: float | None = None,
    platform: str = sys.platform,
    transport: Transport | None = None,
) -> int:
    """`repair [--platform P] [--location L] [--force] [--backfill]`:  replay the start of this host's chats still
    showing "??: ", for the platform named or for every platform whose adapter names them.  This is the verb a host's
    run detached by a chat's start when a pass is due (`repair_after_start`;  no host schedules it):  an
    app-driven chat's hook never runs, so another chat's start is what reaches it.  `--backfill` drains the
    adapter's windowless listing instead (`backfill_sessions`):  every chat whose title lacks its whole identity,
    however old — the ones a start's own windowed repair never reaches (chats from before the hooks were
    installed;  owner ruling AFC-1009, December 16, 2026).  One line
    per chat names the first 8 characters of its session id and whether its letter is back, never a title.  The
    stamp beside the notes throttles the pass to once per REPAIR_SWEEP_SECONDS unless --force, and keeps the
    last pass's outcome (see repair_unlettered), so a detached run's work stays visible after the fact.
    Exit 0, 2 for bad arguments."""
    env = os.environ if env is None else env
    stdout = stdout or sys.stdout
    force = "--force" in argv
    backfill = "--backfill" in argv
    try:
        flags = _flags(
            [word for word in argv if word not in ("--force", "--backfill")],
            ("--platform", "--location"),
        )
    except ValueError:
        stdout.write(REPAIR_USAGE)
        return 2
    where = location(env, platform, flags.get("location", ""))
    if where is None:
        stdout.write("unlettered repair:  %s\n" % NO_LOCATION)
        return 2

    def names_its_chats(spec: PlatformSpec) -> bool:
        return (
            spec.backfill_sessions is not None if backfill else spec.unlettered_sessions is not None
        )

    specs: list[PlatformSpec] = []
    if "platform" in flags:
        name = flags["platform"]
        spec = load_spec(name) if valid_platform(name) else None
        if spec is None:
            stdout.write("unlettered repair:  no adapter for the platform %r\n" % name)
            return 2
        if not names_its_chats(spec):
            stdout.write(
                "unlettered repair:  the %s adapter names no %s chats\n"
                % (name, "backfill" if backfill else "unlettered")
            )
            return 2
        specs.append(spec)
    else:
        for name in adapter_platforms():
            try:
                spec = load_spec(name)
            except Exception:  # noqa: BLE001 - an adapter that cannot load has nothing to repair
                continue
            if spec is None or not names_its_chats(spec):
                continue
            specs.append(spec)
    if not specs:
        stdout.write("unlettered repair:  no platform here names its unlettered chats\n")
        return 0
    stamp = time.time() if now is None else now
    for spec in specs:
        seat = spec.seat_for({}, env)
        if not seat:
            continue
        try:
            done = repair_unlettered(
                spec,
                env,
                seat,
                where,
                now=stamp,
                transport=transport,
                force=force,
                backfill=backfill,
            )
        except Exception as exc:  # noqa: BLE001 - the verb reports, it never fails the caller's job
            stdout.write(
                "%s unlettered repair, %s:  could not run (%s)\n"
                % (spec.display, where, type(exc).__name__)
            )
            continue
        head = "%s unlettered repair, %s:  " % (spec.display, where)
        if "skipped" in done:
            stdout.write(head + "skipped (%s)\n" % done["skipped"])
            if done.get("recorded") is False:
                sys.stderr.write(head + "the pass's outcome could not be recorded\n")
            continue
        asked = done.get("asked") or []
        fixed = set(done.get("repaired") or [])
        for sid in asked:
            stdout.write(
                head + "%s %s\n" % (sid[:8], "letter back" if sid in fixed else "still unlettered")
            )
        for failed_chat in done.get("failures") or []:
            stdout.write(head + "%s failed (%s)\n" % (failed_chat["sid"][:8], failed_chat["error"]))
        stdout.write(head + "%d replayed, %d lettered\n" % (len(asked), len(fixed)))
        if done.get("recorded") is False:
            sys.stderr.write(head + "the pass's outcome could not be recorded\n")
    return 0


def reconcile_main(
    argv: list[str],
    env: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    *,
    now: float | None = None,
    platform: str = sys.platform,
    transport: Transport | None = None,
) -> int:
    """`reconcile [--platform P] [--location L] [--force]`:  settle the note of a chat whose letter the
    assigner no longer holds (AFC-898);  its title keeps the letter (AFC-1018).  One line per chat names the first
    8 characters of its session id and whether its letter was released,  never a title.  The stamp beside the
    notes throttles the pass to once per RECONCILE_SWEEP_SECONDS unless --force.  Exit 0,  2 for bad arguments."""
    env = os.environ if env is None else env
    stdout = stdout or sys.stdout
    force = "--force" in argv
    try:
        flags = _flags([word for word in argv if word != "--force"], ("--platform", "--location"))
    except ValueError:
        stdout.write(RECONCILE_USAGE)
        return 2
    where = location(env, platform, flags.get("location", ""))
    if where is None:
        stdout.write("letter reconcile:  %s\n" % NO_LOCATION)
        return 2
    specs: list[PlatformSpec] = []
    if "platform" in flags:
        name = flags["platform"]
        spec = load_spec(name) if valid_platform(name) else None
        if spec is None:
            stdout.write("letter reconcile:  no adapter for the platform %r\n" % name)
            return 2
        specs.append(spec)
    else:
        for name in adapter_platforms():
            try:
                spec = load_spec(name)
            except Exception:  # noqa: BLE001 - an adapter that cannot load has nothing to reconcile
                continue
            if spec is not None:
                specs.append(spec)
    if not specs:
        stdout.write("letter reconcile:  no platform here names its chats\n")
        return 0
    stamp = time.time() if now is None else now
    for spec in specs:
        seat = spec.seat_for({}, env)
        if not seat:
            continue
        try:
            done = reconcile_letters(
                spec, env, seat, where, now=stamp, transport=transport, force=force
            )
        except Exception as exc:  # noqa: BLE001 - the verb reports,  it never fails the caller's job
            stdout.write(
                "%s letter reconcile, %s:  could not run (%s)\n"
                % (spec.display, where, type(exc).__name__)
            )
            continue
        head = "%s letter reconcile, %s:  " % (spec.display, where)
        if "skipped" in done:
            stdout.write(head + "skipped (%s)\n" % done["skipped"])
            if done.get("recorded") is False:
                sys.stderr.write(head + "the pass's outcome could not be recorded\n")
            continue
        for sid in done.get("retired") or []:
            stdout.write(head + "%s letter released\n" % sid[:8])
        for failed_chat in done.get("failures") or []:
            stdout.write(head + "%s failed (%s)\n" % (failed_chat["sid"][:8], failed_chat["error"]))
        stdout.write(
            head
            + "%d asked, %d retired\n"
            % (int(done.get("asked") or 0), len(done.get("retired") or []))
        )
        if done.get("recorded") is False:
            sys.stderr.write(head + "the pass's outcome could not be recorded\n")
    return 0


def _record_outcome(path: str, now: float, outcome: Mapping[str, Any]) -> bool:
    """Merge a pass's outcome into the repair stamp without moving its `at` backward.  Two passes may overlap
    (the `--force` path ignores the throttle on purpose), and a stamp written with the older pass's `at` would
    roll the throttle window back and lose the newer pass's time (Kody, PR 2307)."""
    stamp = _read_json(path)
    at = max(_seconds(stamp["at"]), now) if "at" in stamp else now
    return _save_json(path, {"at": at, "outcome": outcome})


def repair_command(platform: str, where: str) -> list[str]:
    """The detached run a chat's start sets off:  this checkout's own `platform-letter repair` for one platform and
    location, under the interpreter the hook itself runs on."""
    script = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "platform-letter"
    )
    return [sys.executable, "-B", script, "repair", "--platform", platform, "--location", where]


def _spawn_detached(argv: list[str], env: Mapping[str, str]) -> bool:
    """Start `argv` in a session of its own with no standard streams, and do not wait for it.  False when it could
    not be started."""
    try:
        subprocess.Popen(
            argv,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return True


def repair_after_start(
    chat: Chat, spawn: Callable[[list[str], Mapping[str, str]], bool] | None = None
) -> bool:
    """Set off the unlettered repair for the chat's platform and location, after the chat's own answer is out, when
    the repair stamp says one is due (REPAIR_SWEEP_SECONDS):  one detached `platform-letter repair` run, which
    takes the stamp itself and spends its own time, never the chat's.  This is the repair's only carrier:  no host
    runs a timer for it (the one-Operator rule:  a host requests letters on its chats' own events, and only the
    Eavesdropper sweeps).  Nothing is started for a platform whose row names no "??" chats, for a host that does
    not say where it is, or for a caller that brought its own registry transport or its own environment mapping
    (a test, an embedding caller):  the child reads this process's own settings, so it could not reach the
    registry that caller meant.  Before it spawns, the start takes a spawn claim beside the stamp (an exclusive
    create, held REPAIR_SPAWN_CLAIM_SECONDS), so several chats starting in the same moment set off one run.  True
    when a run was started."""
    spec = chat.spec
    if spec.unlettered_sessions is None or spec.chat_payload is None:
        return False
    if chat.transport is not None or chat.location not in LOCATIONS or not chat.seat:
        return False
    if spawn is None and chat.env is not os.environ:
        return False
    path = repair_stamp_path(chat.env, chat.seat, spec.platform, chat.location)
    stamp = _read_json(path)
    if "at" in stamp and 0 <= chat.now - _seconds(stamp["at"]) < REPAIR_SWEEP_SECONDS:
        return False
    if not _claim(path + ".spawn", REPAIR_SPAWN_CLAIM_SECONDS):
        return False  # another chat's start set off this window's run moments ago
    try:
        started = bool(
            (spawn or _spawn_detached)(repair_command(spec.platform, chat.location), chat.env)
        )
    except Exception:  # noqa: BLE001 - a repair never blocks a chat
        # Nothing was started:  give the claim back, so the next start is not held off
        # for the whole claim TTL by a run that never existed (Kody, PR 2307).
        _release(path + ".spawn")
        return False
    if not started:
        _release(path + ".spawn")
    return started


def reconcile_command(platform: str, where: str) -> list[str]:
    """The detached run a chat's start sets off:  this checkout's own `platform-letter reconcile` for one platform
    and location, under the interpreter the hook itself runs on."""
    script = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "platform-letter"
    )
    return [sys.executable, "-B", script, "reconcile", "--platform", platform, "--location", where]


def reconcile_after_start(
    chat: Chat, spawn: Callable[[list[str], Mapping[str, str]], bool] | None = None
) -> bool:
    """Set off the letter reconcile for the chat's platform and location, after the chat's own answer is out, when
    the reconcile stamp says one is due (RECONCILE_SWEEP_SECONDS):  one detached `platform-letter reconcile` run,
    which takes the stamp itself and spends its own time, never the chat's.

    The pass asks the assigner about every lettered chat of this host,  so it must never run inside a chat's start:
    a hook has a budget,  and a run of API calls across many candidates does not fit in one.  Nothing is started for
    a platform that writes no title,  for a host that does not say where it is,  or for a caller that brought its own
    registry transport or its own environment mapping (a test,  an embedding caller):  the child reads this
    process's own settings,  so it could not reach the registry that caller meant.  Before it spawns,  the start
    takes a spawn claim beside the stamp (an exclusive create,  held REPAIR_SPAWN_CLAIM_SECONDS),  so several chats
    starting in the same moment set off one run.  True when a run was started."""
    spec = chat.spec
    if spec.title_writer is None or chat.location not in LOCATIONS or not chat.seat:
        return False
    if chat.transport is not None or chat.env is not os.environ:
        return False
    path = reconcile_stamp_path(chat.env, chat.seat, spec.platform, chat.location)
    stamp = _read_json(path)
    if "at" in stamp and 0 <= chat.now - _seconds(stamp["at"]) < RECONCILE_SWEEP_SECONDS:
        return False
    if not _claim(path + ".spawn", REPAIR_SPAWN_CLAIM_SECONDS):
        return False  # another chat's start set off this window's run moments ago
    try:
        started = bool(
            (spawn or _spawn_detached)(reconcile_command(spec.platform, chat.location), chat.env)
        )
    except Exception:  # noqa: BLE001 - a reconcile never blocks a chat
        # Nothing was started:  give the claim back,  so the next start is not held off
        # for the whole claim TTL by a run that never existed.
        _release(path + ".spawn")
        return False
    if not started:
        _release(path + ".spawn")
    return started


def _report_gone_after_start(chat: Chat, stdout: TextIO) -> None:
    """The gone reports a chat's start makes, after the chat's own answer is out:  this host's own chats, then the
    chats the platform's app runs at each other location.  Nothing here reaches the chat:  whatever goes wrong is
    swallowed, and each report's stamp holds its next try back for the window."""
    spec = chat.spec
    if spec.gone_sessions is None and spec.gone_elsewhere is None:
        return
    if chat.location not in spec.gone_locations:
        return
    try:
        stdout.flush()
    except (OSError, ValueError):
        pass
    try:
        report_gone(
            spec,
            chat.env,
            chat.seat,
            chat.location,
            now=chat.now,
            transport=chat.transport,
            force=True,
        )
    except Exception:  # noqa: BLE001 - a report never blocks a chat, whatever an adapter or the host does
        pass
    for there in spec.gone_locations:
        if there == chat.location:
            continue
        try:
            report_gone_elsewhere(
                spec, chat.env, chat.seat, there, now=chat.now, transport=chat.transport, force=True
            )
        except Exception:  # noqa: BLE001 - a report never blocks a chat, whatever an adapter or the host does
            pass


GONE_USAGE = "usage: platform-letter gone [--platform P] [--location L] [--apply]\n"
REPAIR_USAGE = (
    "usage: platform-letter repair [--platform P] [--location L] [--force] [--backfill]\n"
)
RECONCILE_USAGE = "usage: platform-letter reconcile [--platform P] [--location L] [--force]\n"


def gone_main(
    argv: list[str],
    env: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    *,
    now: float | None = None,
    platform: str = sys.platform,
    transport: Transport | None = None,
) -> int:
    """`gone [--platform P] [--location L] [--apply]`:  what this host's hooks would report gone, for the platform
    named or for every platform whose adapter names its gone chats (`gone_sessions`, `gone_elsewhere`), and `--apply`
    to report it now, whatever the stamps say.  One line per chat names its letter (a dash for a chat that runs on
    another host, whose letter this host does not know), the first 8 characters of its session id and its location,
    never a title.  Exit 0, 1 when a report was refused or failed, 2 for bad arguments."""
    env = os.environ if env is None else env
    stdout = stdout or sys.stdout
    apply = "--apply" in argv
    try:
        flags = _flags([word for word in argv if word != "--apply"], ("--platform", "--location"))
    except ValueError:
        stdout.write(GONE_USAGE)
        return 2
    where = location(env, platform, flags.get("location", ""))
    if where is None:
        stdout.write("gone report:  %s\n" % NO_LOCATION)
        return 2
    specs: list[PlatformSpec] = []
    if "platform" in flags:
        name = flags["platform"]
        spec = load_spec(name) if valid_platform(name) else None
        if spec is None:
            stdout.write("gone report:  no adapter for the platform %r\n" % name)
            return 2
        if spec.gone_sessions is None and spec.gone_elsewhere is None:
            stdout.write("gone report:  the %s adapter names no gone chats\n" % name)
            return 2
        specs.append(spec)
    else:
        for name in adapter_platforms():
            try:
                spec = load_spec(name)
            except Exception:  # noqa: BLE001 - an adapter that cannot load has nothing to report
                continue
            if spec is None or (spec.gone_sessions is None and spec.gone_elsewhere is None):
                continue
            specs.append(spec)
    stamp = time.time() if now is None else now
    code = 0
    for spec in specs:
        code = max(code, _gone_for(spec, env, where, stdout, stamp, apply, transport))
    return code


def _gone_for(
    spec: PlatformSpec,
    env: Mapping[str, str],
    where: str,
    stdout: TextIO,
    now: float,
    apply: bool,
    transport: Transport | None,
) -> int:
    """`gone` for one platform:  this host's own chats, then each other location's, with the lines for each and
    the report when `apply`.  The worst exit status of them."""
    seat = spec.seat_for({}, env)
    code = 0
    if where not in spec.gone_locations:
        return 0
    for there in (where, *(loc for loc in spec.gone_locations if loc != where)):
        local = there == where
        if (spec.gone_sessions if local else spec.gone_elsewhere) is None or not seat:
            continue
        head = "%s gone report, %s:  " % (spec.display, there)

        def tag(row: Mapping[str, Any], there: str = there) -> str:
            letter = row["label"] or "-"
            return "%s %s (%s, %s)" % (spec.display, letter, row["session_id"][:8], there)

        try:
            if apply and local:
                done = report_gone(spec, env, seat, there, now=now, transport=transport, force=True)
            elif apply:
                done = report_gone_elsewhere(
                    spec, env, seat, there, now=now, transport=transport, force=True
                )
            elif local:
                done = {"gone": gone_chats(spec, env, seat, there, now, rewrite=False)}
            else:
                sent = _read_json(gone_stamp_path(env, seat, spec.platform, there)).get("sent")
                done = {"gone": gone_chats_elsewhere(spec, env, there, sent)[0]}
        except Exception as exc:  # noqa: BLE001 - an adapter that cannot say reports nothing
            stdout.write(head + "could not read this host's chats (%s)\n" % type(exc).__name__)
            code = max(code, 1)
            continue
        gone = done.get("gone") or []
        if not apply:
            stdout.writelines("would report %s\n" % tag(row) for row in gone)
            stdout.write(
                head + "%d gone  (dry run:  nothing sent;  --apply reports them now)\n" % len(gone)
            )
        elif "error" in done:
            stdout.write(head + "%d gone, not reported:  %s\n" % (len(gone), done["error"]))
            code = max(code, 1)
        else:
            closed, in_use = set(done.get("closed") or []), set(done.get("kept") or [])
            for row in gone:
                sid = row["session_id"]
                word = (
                    "reported" if sid in closed else "in use, kept" if sid in in_use else "not open"
                )
                stdout.write("%s %s\n" % (word, tag(row)))
            stdout.write(
                head
                + "%d gone, %d closed now, %d kept (in use)\n"
                % (len(gone), len(closed), len(in_use))
            )
    return code


# --------------------------------------------------------------------------------------------
# Installing hooks into a JSON hook file (once per host)
# --------------------------------------------------------------------------------------------


# Opening a missing script directly makes Python exit 2, which can block a
# Codex prompt.  Check from the isolated interpreter so a rollback is a no-op
# regardless of which shell the Windows hook runner uses.
_WINDOWS_HOOK_LAUNCHER = (
    "import os,runpy,sys;sys.argv.pop(0);"
    "os.path.isfile(sys.argv[0]) and runpy.run_path(sys.argv[0],run_name='__main__')"
)


def command_for(
    home: str, platform: str, where: str = "", mac: str = "", registry: str = ""
) -> str:
    """The hook command an adapter's hook file carries: this host's own `platform-letter` by absolute path, with the
    location, and the Mac's ssh destination when the host was given one, as flags (a hook file has no env block to
    put them in)."""
    if sys.platform == "win32":
        # Hooks start in the project's working directory.  Use the installed interpreter
        # and script explicitly, without relying on a file association or PATH lookup.
        paths = [value.replace("\\", "/") for value in (sys.executable or "", checkout_script())]
        if any(not re.fullmatch(r"[A-Za-z]:/[\w ./()+-]+", value) for value in paths):
            raise ValueError("the Windows hook needs plain absolute installation paths")
        command = subprocess.list2cmdline(
            [paths[0], "-I", "-B", "-Xutf8", "-c", _WINDOWS_HOOK_LAUNCHER, paths[1]]
        )
    else:
        command = shlex.quote(os.path.join(home, ".local", "bin", ENTRY))
    parts = [
        command,
        "hook",
        "--platform",
        platform,
    ]
    if where:
        parts += ["--location", where]
    if mac and MAC_SSH_RE.fullmatch(mac):
        parts += ["--mac-ssh", mac]
    if registry and MAC_SSH_RE.fullmatch(registry):
        parts += ["--registry-ssh", registry]
    return " ".join(parts)


def _strings(value: object) -> Iterator[str]:
    """The command strings in a hook entry, and only those:  a plain string, and what sits under a `command` key at any
    depth (a group's `hooks[].command` included), as a string or a list of strings.  A matcher, a description or any other
    text of an entry is never a command, so it can never make an entry look like one."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            if key == "command":
                for text in item if isinstance(item, list) else [item]:
                    if isinstance(text, str):
                        yield text
            elif isinstance(item, (Mapping, list)):
                yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, (Mapping, list)):
                yield from _strings(item)
            elif isinstance(item, str):
                yield item


def _flag(words: list[str], name: str) -> str:
    for i, word in enumerate(words):
        if word == name and i + 1 < len(words):
            return words[i + 1]
        if word.startswith(name + "="):
            return word[len(name) + 1 :]
    return ""


#: The commands of the two letter clients this table replaced, and the platform whose entries they are.
RETIRED_HOOKS = {"simple-chat": "claude", "mm-session-letter": "minimax"}


#: Set in the environment of a process this client re-ran through the host's own `platform-letter`, so that happens once.
ENV_WRAPPED = "SIMPLE_TOOLS_LETTER_WRAPPED"
#: What re-runs the process (a test replaces it).  `os.execve` does not return.
_exec = os.execve


def host_wrapper(env: Mapping[str, str]) -> str:
    """This host's own `platform-letter` command (`<home>/.local/bin/platform-letter`), the one every installed hook
    runs, when it is there and can be run, else "".  On the Mac it is a host-installed script, not part of this
    repository, that puts the registry settings into the environment before it runs the checkout's
    scripts/platform-letter;  this client never reads that script's source file itself."""
    home = _text(env.get("HOME"))
    path = os.path.join(home, ".local", "bin", ENTRY) if home else ""
    return path if path and os.path.isfile(path) and os.access(path, os.X_OK) else ""


def through_wrapper(argv: list[str], env: Mapping[str, str]) -> None:
    """Re-run `argv` as this host's own `platform-letter` does, when the process was started without the registry
    settings:  `simple-chat letter ...` is a command a hook of the retired Claude client still runs, and a hook is
    launched with no profile, so its environment holds neither the registry URL nor its key.  The host's wrapper is
    what puts them there, and nothing here reads a file of the host's to get them.

    It replaces this process once (ENV_WRAPPED says it did) and only for the real process environment, with the
    arguments as given and the standard input as it is.  With the settings already in the environment, with no
    wrapper on the host, or when the replacement fails, it returns and the command runs in this process, as it did."""
    from . import registry_api as RA

    if env is not os.environ or env.get(ENV_WRAPPED):
        return
    if _text(env.get(RA.URL_ENV)) and _text(env.get(RA.KEY_VAR)):
        return
    path = host_wrapper(env)
    if not path:
        return
    if os.path.realpath(path) == os.path.realpath(checkout_script()):
        return  # a plain link to the checkout's own script sets nothing:  re-running it would only run this again
    try:
        _exec(path, [path, *argv], {**env, ENV_WRAPPED: "1"})
    except OSError:
        return  # it could not be run:  this process goes on without it


def retired_argv(program: str, argv: list[str], env: Mapping[str, str]) -> list[str] | None:
    """`argv` as this client reads it, when it came in as a command line of the retired client `program`.

    The hooks a retired client installed stay in a platform's hook file until someone runs `install`, and the
    runtime under them changes first.  So `simple-chat letter hook`, with no --platform, is the hook of the
    platform that client served (RETIRED_HOOKS), and what that client read from the environment (the spec's
    `retired_env`) is read here as the flags it means.  The same holds for its `install` and `registry` forms, and its
    `--remote` is `--mac-ssh`.  A command line that names a platform is this client's own and is left as it is.
    None when the retired client's own off switch is set:  the hook does nothing."""
    platform = RETIRED_HOOKS.get(program, "")
    if not platform or not argv or argv[0] not in ("hook", "install", "registry"):
        return argv
    if _flag(argv[1:], "--platform"):
        return argv
    spec = load_spec(platform)
    names = spec.retired_env if spec is not None else {}
    if argv[0] == "hook" and _text(env.get(names.get("off", ""))) == "0":
        return None
    words = [("--mac-ssh" if word == "--remote" else word) for word in argv]
    words += ["--platform", platform]
    # What the retired client read from the environment is read as the flag it means, for every verb whose parser takes
    # that flag (`hook` and `install` take both, `registry` takes --location), and never over a flag already given.
    takes = {
        "hook": ("--location", "--mac-ssh"),
        "install": ("--location", "--mac-ssh"),
        "registry": ("--location",),
    }
    for flag in takes[argv[0]]:
        value = _text(env.get(names.get(flag, "")))
        if value and not _flag(words[1:], flag):
            words += [flag, value]
    return words


def installed_command(entry: object, platform: str) -> list[str] | None:
    """The words of the command in a hook entry when it is this platform's `platform-letter hook` (or `simple-chat
    letter hook`, the same command), else None.  The entry may have any shape: every string in it is looked at.

    The hooks installed before Claude and MiniMax joined the table (`simple-chat letter hook` with no --platform, and
    `mm-session-letter hook-...`) count as theirs (RETIRED_HOOKS), so `install` replaces them in place instead of
    adding a second set."""
    for text in _strings(entry):
        try:
            words = shlex.split(text)
        except ValueError:
            continue
        if words and re.fullmatch(
            r"python[0-9.]*(?:\.exe)?", os.path.basename(words[0]), re.IGNORECASE
        ):
            # An interpreter run on the script by path (`python3 -I -B <checkout>/scripts/platform-letter hook ...`):
            # that is this command too, with no wrapper of the host's in front of it.
            words = words[1:]
            while words and words[0].startswith("-"):
                if words[0] == "-c":
                    words = words[2:] if words[1:2] == [_WINDOWS_HOOK_LAUNCHER] else []
                    break
                words = words[1:]
        program = os.path.basename(words[0]) if words else ""
        if program == ENTRY and words[1:2] == ["hook"]:
            rest = words[2:]
        elif program == "simple-chat" and words[1:3] == ["letter", "hook"]:
            rest = words[3:]
        elif program in RETIRED_HOOKS and words[1:2] and words[1].startswith("hook-"):
            rest = []
        else:
            continue
        named = _flag(rest, "--platform") or RETIRED_HOOKS.get(program, "")
        if named == platform:
            return words
    return None


# A hook entry is often a group (Claude Code and Codex: a matcher and a list of hooks), and the group can hold hooks
# that are not ours, under a matcher that is not ours.  The installer therefore works on this platform's own command
# object (the dict that holds the command string) and leaves the rest of the group as it finds it.
_GONE = object()


def _hook_objects(entries: Iterable[Any]) -> list[dict[str, Any]]:
    """Every hook-level dict under one event's entries:  each hook of a group, and an entry that is a hook itself."""
    found: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if isinstance(entry.get("hooks"), list):
            found.extend(hook for hook in entry["hooks"] if isinstance(hook, dict))
        else:
            found.append(entry)
    return found


def _other_hooks(events: Mapping[str, Any], platform: str) -> dict[str, int]:
    """The hooks a hook file holds that are neither this platform's command nor its retired one, counted by event,
    under every event the file names, a nonstandard one too:  what no install of this platform may start running."""
    found: dict[str, int] = {}
    for event, entries in events.items():
        count = sum(
            1
            for hook in _hook_objects(entries if isinstance(entries, list) else [])
            if not installed_command(hook, platform) and not _is_retired(hook, platform)
        )
        if count:
            found[str(event)] = count
    return found


def _is_retired(node: dict[str, Any], platform: str) -> bool:
    """The dict's own `command` is a `hook-...` command of the retired program this platform's row replaced
    (RETIRED_HOOKS), as a string or in a list of strings.  Such an entry is the retired client's under ANY event, also one
    this row hooks nothing on (the retired MiniMax client had a PreToolUse hook)."""
    value = node.get("command")
    for text in value if isinstance(value, list) else [value]:
        if not isinstance(text, str):
            continue
        try:
            words = shlex.split(text)
        except ValueError:
            continue
        program = os.path.basename(words[0]) if words else ""
        if RETIRED_HOOKS.get(program) != platform:
            continue
        if words[1:2] and words[1].startswith("hook-"):  # `mm-session-letter hook-stop`
            return True
        # `simple-chat letter hook`, with no --platform:  the Claude hook the retired client installed.
        if (
            program == "simple-chat"
            and words[1:3] == ["letter", "hook"]
            and not _flag(words[3:], "--platform")
        ):
            return True
    return False


def _is_ours(node: dict[str, Any], platform: str) -> bool:
    """The dict's own `command` is this platform's command, as a string or in a list of strings.  Nothing else in the dict
    counts:  a matcher or a description that names the command does not make the entry ours."""
    value = node.get("command")
    return any(
        isinstance(s, str) and installed_command(s, platform)
        for s in (value if isinstance(value, list) else [value])
    )


def _command_objects(node: Any, platform: str) -> list[dict[str, Any]]:
    """The dicts in a hook entry that hold this platform's command string directly (the entry itself, when flat)."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        if _is_ours(node, platform):
            found.append(node)
        for value in node.values():
            if isinstance(value, (dict, list)):
                found += _command_objects(value, platform)
    elif isinstance(node, list):
        for item in node:
            found += _command_objects(item, platform)
    return found


def _entry_timeouts(node: Any, platform: str) -> list[float]:
    """The timeouts, in seconds, of the hook entries that hold this platform's command.  A timeout that is not whole seconds is rounded up, so an entry the runtime refuses is never  rounded down into the range it accepts."""
    out: list[float] = []
    for obj in _command_objects(node, platform):
        value = obj.get("timeout")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            ms = obj.get("timeoutMs")
            if isinstance(ms, bool) or not isinstance(ms, (int, float)):
                continue
            out.append(float(math.ceil(ms / 1000)))
            continue
        out.append(float(value))
    return out


def _strip(
    node: Any, platform: str, ours: Callable[[dict[str, Any], str], bool] | None = None
) -> Any:
    """A copy of `node` without this platform's command objects (or without the ones `ours` picks).  A group that
    loses its last hook goes with it (`_GONE`), and a group that keeps another tool's hook keeps its matcher and
    that hook."""
    ours = ours or _is_ours
    if isinstance(node, list):
        return [k for k in (_strip(item, platform, ours) for item in node) if k is not _GONE]
    if not isinstance(node, dict):
        return node
    if ours(node, platform):
        return _GONE
    out: dict[str, Any] = {}
    for key, value in node.items():
        if isinstance(value, (dict, list)):
            kept = _strip(value, platform, ours)
            if kept is _GONE or (isinstance(value, list) and value and not kept):
                return _GONE
            out[key] = kept
        else:
            out[key] = value
    return out


def _renew(node: Any, platform: str, fresh: dict[str, Any], used: list[bool]) -> Any:
    """A copy of `node` with the first command object of this platform (in document order, across the entries sharing
    `used`) replaced by `fresh` where it stands, and every later one taken out like `_strip` does."""
    if isinstance(node, list):
        return [k for k in (_renew(item, platform, fresh, used) for item in node) if k is not _GONE]
    if not isinstance(node, dict):
        return node
    if _is_ours(node, platform):
        if used[0]:
            return _GONE
        used[0] = True
        return copy.deepcopy(fresh)
    out: dict[str, Any] = {}
    for key, value in node.items():
        if isinstance(value, (dict, list)):
            kept = _renew(value, platform, fresh, used)
            if kept is _GONE or (isinstance(value, list) and value and not kept):
                return _GONE
            out[key] = kept
        else:
            out[key] = value
    return out


def _vacant(node: Any) -> bool:
    """True for a document that holds nothing but empty objects and lists: the file has nothing left worth keeping."""
    if isinstance(node, dict):
        return all(_vacant(v) for v in node.values())
    if isinstance(node, list):
        return all(_vacant(v) for v in node)
    return False


def hooks_key(doc: dict[str, Any]) -> dict[str, Any]:
    """Where Claude Code and Codex style files keep their events: the top-level "hooks" object."""
    hooks = doc.get("hooks")
    if hooks is None:
        hooks = doc["hooks"] = {}
    if not isinstance(hooks, dict):
        raise ValueError("the hooks field is not an object")
    return hooks


def named_group(name: str, **defaults: Any) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Where a file of named hook groups keeps this adapter's events: the object under the key `name`, created with
    `defaults` (such as enabled: true) when it is absent."""

    def locate(doc: dict[str, Any]) -> dict[str, Any]:
        group = doc.get(name)
        if group is None:
            group = doc[name] = dict(defaults)
        if not isinstance(group, dict):
            raise ValueError("the %s group is not an object" % name)
        return group

    return locate


def command_entry(command: str, timeout: int, event: str) -> dict[str, Any]:
    """One hook entry in the shape Claude Code and Codex use."""
    return {"hooks": [{"type": "command", "command": command, "timeout": timeout}]}


@dataclass(frozen=True)
class JsonHookInstaller:
    """How an adapter's platform keeps its hooks, for `install_json_hooks`.

    path         the hook file, under the home directory unless absolute (~/.codex/hooks.json)
    events       the platform's event names this adapter hooks, with a timeout in seconds each (a SessionEnd
                 budget is often 1.5 seconds, too short for the ssh hop, so every entry names its own)
    locate       finds the object that maps an event name to its list of entries, creating it when absent
    build        builds one entry from (command, timeout, event) in the platform's own shape
    whole_file   the file holds only this adapter's hooks (a ~/.grok/hooks/*.json file of its own): --remove
                 deletes it, after a backup, once no hook is left
    trust        what the platform needs after a hook is added (Codex trusts each new entry by hash, Muse needs
                 its plugin approved): reported in the install answer for the owner or the orchestrator to run;
                 the installer never runs it
    timeout_cap  the largest timeout this platform's runtime accepts for one command hook, in seconds (0 when
                 the limit is not known):  a runtime that refuses a longer timeout never runs that hook, so an
                 entry over the cap is a hook that looks installed and does nothing.  The installer refuses to
                 write one and `--check` reports a longer installed one as not current
    enable_flag  the switch a runtime keeps off until it is true, beside the events (ZCode's `enabled`, whose
                 default is off):  an install that leaves this adapter's entries in the file turns it on when
                 the file does not name it, never changes a value that is there (a person's or a platform's
                 `false` stays), and `--check` answers `enabled` and fails while the entries sit in a file
                 whose switch is not true
    enable_in    finds the object that holds that switch, the one `locate` found the events in;  given with
                 enable_flag
    """

    path: str
    events: Mapping[str, int]
    locate: Callable[[dict[str, Any]], dict[str, Any]] = hooks_key
    build: Callable[[str, int, str], Any] = command_entry
    whole_file: bool = False
    trust: str = ""
    timeout_cap: int = 0
    enable_flag: str = ""
    enable_in: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None

    def for_host(self, platform: str, location: str) -> JsonHookInstaller:
        """Reserve time for local title writes after a slow registry hop."""
        if sys.platform != "win32" or location != "aws":
            return self
        spec = load_spec(platform)
        if not spec or "aws" not in spec.locations:
            return self
        minimum = REGISTRY_SSH_SECONDS + 10
        if self.timeout_cap:
            minimum = min(minimum, self.timeout_cap)
        return replace(self, events={k: max(t, minimum) for k, t in self.events.items()})


@dataclass(frozen=True)
class InstallOptions:
    platform: str
    location: str = ""
    check: bool = False
    remove: bool = False
    mac_ssh: str = ""
    registry_ssh: str = ""


def _write_private(path: str, data: bytes, mode: int, *, exclusive: bool = False) -> None:
    """Write a file that may hold secrets: created 0600, flushed and fsynced, then given `mode`; nothing is ever
    readable by others while it is written.  With `exclusive` an existing file is an error (FileExistsError), never
    overwritten."""
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_TRUNC)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(path, mode)


def _prune_backups(path: str, keep: int = 3) -> int:
    """Drop the oldest `.bak-letter-` copies of the hook file beside it, keeping the newest few.

    The names carry a UTC stamp, so they sort in the order they were made.  The copies are the installer's own
    safety net, and the reconcile runs on every hook event, so the net is kept small on purpose:  a file that
    stays stale must not grow a copy per event."""
    folder = os.path.dirname(path) or "."
    prefix = os.path.basename(path) + ".bak-letter-"
    try:
        names = sorted(n for n in os.listdir(folder) if n.startswith(prefix))
    except OSError:
        return 0
    dropped = 0
    for name in names[: max(0, len(names) - keep)]:
        try:
            os.remove(os.path.join(folder, name))
            dropped += 1
        except OSError:
            pass
    return dropped


def _backup(path: str) -> str:
    """Copy `path` to `<path>.bak-letter-<UTC stamp>` (0600) and return the new name.  The stamp has microseconds and
    a name that is taken gets a counter, so two rewrites in the same moment (an install, then a remove) never share a
    backup: the first one holds the file as the owner left it."""
    with open(path, "rb") as src:
        data = src.read()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    for n in range(1000):
        name = "%s.bak-letter-%s%s" % (path, stamp, "-%d" % n if n else "")
        try:
            _write_private(name, data, 0o600, exclusive=True)
        except FileExistsError:
            continue
        return name
    raise OSError("no free backup name for %s" % path)


def _plan_event(
    installer: JsonHookInstaller,
    events: Mapping[str, Any],
    ev: str,
    timeout: int,
    command: str,
    platform: str,
    remove: bool,
) -> tuple[list[Any], list[Any]]:
    """(the entries `ev` holds after the install or the remove, the entries it holds now)."""
    entries = list(events.get(ev) or [])
    if remove:
        return _strip(entries, platform), entries
    wanted = installer.build(command, timeout, ev)
    if not any(installed_command(e, platform) for e in entries):
        return [*entries, wanted], entries
    fresh = next(iter(_command_objects(wanted, platform)), wanted)
    return _renew(entries, platform, fresh, [False]), entries


def install_json_hooks(
    installer: JsonHookInstaller, opts: InstallOptions, env: Mapping[str, str], stdout: TextIO
) -> int:
    """Add (or, with remove, take out; with check, report) one adapter's hooks in a JSON hook file.

    It is idempotent: an entry that is already current is left where it is, an outdated one is replaced in place,
    and a missing one is appended, so running it twice changes nothing and no other hook is ever removed or
    reordered.  Only this platform's own command is touched: a group that also holds another tool's hook
    keeps its matcher and that hook, and a group is dropped only when it has no hook left.  A file it
    rewrites is backed up first (`<file>.bak-letter-<UTC stamp>`, 0600, a name no earlier backup has) and keeps its
    mode.  A file that is not the shape the adapter's `locate` expects is refused, never edited.  The
    location goes into the hook command as a flag; running it again without one keeps the one already installed.

    A hook of the retired client this platform's row replaced is taken out wherever it is, also under an event the
    row hooks nothing on, by an install and by a remove.  The wrappers that client left on the host (the spec's `retired_files`)
    are named in the answer and never deleted here, and `--check` answers exit 1 while either is still there.  With
    the Mac's ssh destination on the command, the answer carries the authorized_keys line for the Mac's owner to
    add (`parent_key_line`).  A runtime whose config-file hooks stay off until a switch is true (`enable_flag`)
    gets that switch turned on, in the same write, when an install leaves entries in a file that does not name
    it and holds no hook that is not this platform's;  a value that is there is never changed, and an install
    that finds another tool's hook in a file without the switch writes nothing and names them."""
    home = profile_home(env)
    path = installer.path if os.path.isabs(installer.path) else os.path.join(home, installer.path)
    if opts.location and opts.location not in LOCATIONS:
        return _emit(stdout, {"error": "--location must be mac, server or aws"}, 2)
    if os.path.islink(os.path.dirname(path)):
        # A hooks folder that is a link is not ours to write through:  the file would land wherever the link
        # points, and a folder someone else owns would take the host's hooks.
        return _emit(stdout, {"error": "the hooks folder is a link", "path": path}, 2)
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        existed = True
    except FileNotFoundError:
        doc, existed = {}, False
    except ValueError:
        return _emit(stdout, {"error": "%s is not valid JSON" % path}, 2)
    if not isinstance(doc, dict):
        return _emit(stdout, {"error": "%s is not a JSON object" % path}, 2)
    try:
        events = installer.locate(doc)
        for name in installer.events:
            if events.get(name) is not None and not isinstance(events[name], list):
                raise ValueError("the %s field is not a list" % name)
    except ValueError as exc:
        return _emit(stdout, {"error": "%s: %s" % (path, exc)}, 2)
    platform = opts.platform
    cap = installer.timeout_cap
    over = {ev: t for ev, t in installer.events.items() if cap and t > cap}
    if over and not opts.remove and not opts.check:
        # A runtime that refuses this timeout never runs the hook, so the installer writes nothing at all.
        return _emit(
            stdout,
            {
                "platform": platform,
                "path": path,
                "refused": "timeout_over_cap",
                "cap": cap,
                "timeouts": over,
            },
            1,
        )
    already = [
        installed_command(e, platform) for ev in installer.events for e in events.get(ev) or []
    ]
    inherited = next((w for w in already if w), [])
    spec = load_spec(platform)
    where = opts.location or _flag(inherited, "--location")
    mac = opts.mac_ssh or _flag(inherited, "--mac-ssh")
    # A retired hook can carry these nonsecret settings in the JSON env block instead of command flags.  The
    # replacement names its platform explicitly, so retired_argv will no longer translate that environment.
    # Read only this adapter's declared names, and only when no explicit/current command setting wins.
    legacy = doc.get("env")
    if spec is not None and isinstance(legacy, dict):
        old_where = legacy.get(spec.retired_env.get("--location"))
        old_mac = legacy.get(spec.retired_env.get("--mac-ssh"))
        if not where and isinstance(old_where, str) and old_where.strip() in LOCATIONS:
            where = old_where.strip()
        if not mac and isinstance(old_mac, str) and MAC_SSH_RE.fullmatch(old_mac.strip()):
            mac = old_mac.strip()
    # Apply the reserve only after resolving explicit, inherited and retired locations.
    # The cap check above still rejects adapters whose own declared timeout is invalid.
    installer = installer.for_host(platform, where)
    registry = opts.registry_ssh or _flag(inherited, "--registry-ssh")
    if where == "aws" and not opts.remove and not registry:
        return _emit(stdout, {"error": "--location aws needs --registry-ssh"}, 2)
    if registry and (where != "aws" or not MAC_SSH_RE.fullmatch(registry)):
        return _emit(stdout, {"error": "invalid registry SSH destination or location"}, 2)
    try:
        command = "" if opts.remove else command_for(home, platform, where, mac, registry)
    except ValueError as exc:
        return _emit(stdout, {"error": str(exc)}, 2)
    # A runtime that keeps its hooks off until a switch is true (ZCode's `enabled`, off by default):  an install
    # that leaves this adapter's entries in the file turns the switch on when the file does not name it, in the
    # same write as the entries, and never changes a value that is there.  It is never turned on over hooks that
    # are not this platform's:  while the switch is unnamed the runtime runs none of them, so an install that
    # finds one writes nothing and names them (`other_hooks`), and the owner names the switch or takes them out.
    # A check and a removal only read the switch.
    switch = installer.enable_in(doc) if installer.enable_flag and installer.enable_in else None
    switch = switch if isinstance(switch, dict) else None
    unnamed = switch is not None and installer.enable_flag not in switch
    others = _other_hooks(events, platform) if unnamed else {}
    if others and not opts.check and not opts.remove:
        held = sum(others.values())
        return _emit(
            stdout,
            {
                "platform": platform,
                "path": path,
                "refused": "switch_unnamed_with_other_hooks",
                "enabled": None,
                "other_hooks": others,
                "switch_note": (
                    "%s is not named in this file, and it holds %d hook%s that are not this platform's, which that"
                    " switch would start running with ours:  nothing was written.  Name it true in the file yourself"
                    " when those hooks should run too, or take them out, then install again;  the check answers"
                    " hooks_off until then."
                    % (installer.enable_flag, held, "" if held == 1 else "s")
                ),
            },
            1,
        )
    turned_on = ""
    if unnamed and not opts.check and not opts.remove:
        switch[installer.enable_flag] = True
        turned_on = installer.enable_flag
    enabled = (
        switch.get(installer.enable_flag) if switch is not None and installer.enable_flag else None
    )
    off = bool(installer.enable_flag) and enabled is not True
    have = {
        ev: any(installed_command(e, platform) for e in events.get(ev) or [])
        for ev in installer.events
    }
    # What the retired client left:  its hooks on events this row hooks nothing on, and its wrappers.
    stray = {
        ev: _strip(entries, platform, _is_retired)
        for ev, entries in events.items()
        if ev not in installer.events and isinstance(entries, list)
    }
    stray = {ev: kept for ev, kept in stray.items() if kept != events[ev]}
    files = [
        os.path.join(home, name)
        for name in (spec.retired_files if spec is not None else ())
        if os.path.lexists(os.path.join(home, name))
    ]
    key = {}
    if mac and not opts.remove:
        # The Mac's owner adds the line, with this host's public key:  no installer edits authorized_keys.
        key = {
            "mac_authorized_keys": parent_key_line(),
            "mac_note": "add that line to ~/.ssh/authorized_keys ON THE MAC, with this host's public key in place"
            " of <key-type> <public-key>, this host's address in place of <server-ip>, and the Mac's own checkout's"
            " scripts/platform-letter as the path (`platform-letter parent-key-line --from <address>` run on the Mac"
            " prints the line with it);  the Mac's owner adds it, this installer never edits that file",
        }
    if opts.check:
        current = {}
        over_cap = {}
        for ev, timeout in installer.events.items():
            new, entries = _plan_event(installer, events, ev, timeout, command, platform, False)
            current[ev] = have[ev] and new == entries  # an install would change nothing
            if cap:
                longer = [t for t in _entry_timeouts(entries, platform) if t > cap]
                if timeout > cap:
                    # The adapter's own timeout is one this platform's runtime refuses, so an install
                    # would write an entry that never runs:  the entry is not current either, and the
                    # answer names the timeout.
                    longer = longer + [timeout]
                if longer:
                    # Installed, and a timeout this platform's runtime refuses:  the entry never runs, so the
                    # hook is not current however close it is to the wanted one.
                    current[ev] = False
                    over_cap[ev] = longer
        from . import registry_api as RA

        # What a hook launched from this environment would find:  the registry settings, by name and never by value.
        # A hook runs with no profile, so run this through the host's `platform-letter` from a clean environment.
        answer = {
            "platform": platform,
            "path": path,
            "installed": have,
            "current": current,
            "registry": (
                {"configured": True, "transport": "ssh", "verified": False}
                if registry
                else RA.configuration(env)
            ),
            **({"over_cap": over_cap} if over_cap else {}),
            **key,
        }
        if stray or files:
            # Not current:  an install takes the retired hooks out, and the owner retires the files.
            answer["retired"] = {"hooks": sorted(stray), "files": files}
        if installer.enable_flag:
            # What the file says about the switch, and why an entry that is there may still never run.
            answer["enabled"] = enabled
            if others:
                answer["other_hooks"] = others
            if off:
                answer["hooks_off"] = (
                    "%s is not named in this file, and it holds hooks that are not this platform's, which the"
                    " switch would start as well:  the installer left it alone, so these entries never run until"
                    " the owner names it" % installer.enable_flag
                    if others
                    else "%s is not true in this file, so these entries never run"
                    % installer.enable_flag
                )
        # Exit 0 only when every hook is installed AND current (an install would change nothing), no retired hook or
        # wrapper is left, and the runtime's switch is on:  an entry that is there but outdated, or one in a file
        # whose hooks are off, is not a pass.
        ok = all(have.values()) and all(current.values()) and not (stray or files) and not off
        return _emit(stdout, answer, 0 if ok else 1)
    changed = []
    for ev, kept in stray.items():
        changed.append(ev)
        if kept:
            events[ev] = kept
        else:
            events.pop(ev, None)
    for ev, timeout in installer.events.items():
        new, entries = _plan_event(installer, events, ev, timeout, command, platform, opts.remove)
        if new != entries:
            changed.append(ev)
        if new:
            events[ev] = new
        else:
            events.pop(ev, None)
    drop = installer.whole_file and opts.remove and _vacant(doc)
    left = {"retired_files": files} if files else {}
    if turned_on:
        changed.append(turned_on)
    if not changed:
        return _emit(stdout, {"platform": platform, "changed": [], "path": path, **left, **key}, 0)
    backup = ""
    if existed:
        file_mode = os.stat(path).st_mode & 0o777
        backup = _backup(path)
    else:
        file_mode = 0o600
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    if drop:
        os.remove(path)
    else:
        body = (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        # A hook file that is a link (a dotfiles repo keeps it) is written where the link points:  the temporary file
        # goes beside the real file and replaces IT, so the link stays a link and the real file keeps its place.
        real = os.path.realpath(path)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(real), prefix=".letter-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(body)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, file_mode)
            os.replace(tmp, real)
            _sync_folder(os.path.dirname(real))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    answer = {
        "platform": platform,
        "changed": changed,
        "path": path,
        "backup": backup,
        **left,
        **key,
        **({"enabled": enabled} if installer.enable_flag else {}),
    }
    if drop:
        answer["removed_file"] = True
    if not opts.remove:
        answer["command"] = command
        if installer.trust:
            answer["trust"] = installer.trust
    return _emit(stdout, answer, 0)


def reconcile_hooks(platform: str, env: Mapping[str, str]) -> dict[str, Any]:
    """Bring this platform's installed hook file up to what its row declares, and answer what changed.

    A host's hook file is written once, by hand, and a row that gains an event later leaves that file
    stale:  the event the row now hooks is never delivered, so the hook never runs for it.  A MiniMax Code
    chat whose UserPromptSubmit entry was never installed kept the name the runtime gave it, in whatever
    language that name was written, and never carried its letter;  a sub-thread whose SubagentStart entry
    was never installed held no letter at all.  This is the one place that closes that gap, and it runs
    from the hook itself, so a host that runs the hook at all is brought current without a person running
    the installer.

    The reconcile goes through the shared installer, so it does exactly what an install of this platform
    does:  it adds the event that is missing, replaces an entry of this platform that is outdated, and takes
    a retired hook of this platform out.  A file this installer does not own is left exactly as it is, and a
    platform with no installer is left alone.  Only this platform's own entries are ever touched:  an entry
    of another tool in the same file is left where it is, and one of this platform that another tool owns
    is not taken out either.

    A platform whose runtime trusts a hook entry by hash (Codex, Clutch) needs that step run by the owner
    before the new event is delivered.  The installer's answer names it, and the reconcile writes it beside
    the hook file as `<file>.letter-trust` and keeps reconciling while that marker is there, so the step
    stays visible instead of being forgotten;  removing the marker says it is done.
    """
    adapter = load_adapter(platform)
    installer = getattr(adapter, "INSTALL", None)
    if not isinstance(installer, JsonHookInstaller):
        return {}
    home = profile_home(env)
    path = installer.path if os.path.isabs(installer.path) else os.path.join(home, installer.path)
    if os.path.islink(os.path.dirname(path)):
        # A hooks folder that is a link is not ours to write through:  the file would land wherever the link
        # points, and a folder someone else owns would take the host's hooks.
        return {"platform": platform, "path": path, "refused": "the hooks folder is a link"}
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return {}  # no file, or a file this installer does not own:  nothing to reconcile
    if not isinstance(doc, dict):
        return {}
    try:
        events = installer.locate(doc)
    except ValueError:
        return {}
    # What an install of this platform would write here, and what the file holds now:  an event with no entry
    # of ours is missing, and an event whose entry is not the one this row declares is stale.  A stale entry
    # looks installed and does nothing, so it is brought current as well.
    already = [
        installed_command(e, platform) for ev in installer.events for e in events.get(ev) or []
    ]
    inherited = next((w for w in already if w), [])
    installer = installer.for_host(platform, _flag(inherited, "--location"))
    try:
        command = command_for(
            home,
            platform,
            _flag(inherited, "--location"),
            _flag(inherited, "--mac-ssh"),
            _flag(inherited, "--registry-ssh"),
        )
    except ValueError as exc:
        return {"platform": platform, "error": str(exc)}
    missing = []
    stale = []
    for ev, timeout in installer.events.items():
        entries = list(events.get(ev) or [])
        if not any(installed_command(e, platform) for e in entries):
            missing.append(ev)
            continue
        planned, _ = _plan_event(installer, events, ev, timeout, command, platform, False)
        if planned != entries:
            stale.append(ev)
    marker = path + ".letter-trust"
    pending = ""
    try:
        with open(marker, encoding="utf-8") as fh:
            pending = fh.read(4096).strip()
    except (OSError, ValueError):
        pending = ""
    if not missing and not stale and not pending:
        return {}
    out = io.StringIO()
    install_json_hooks(installer, InstallOptions(platform), env, out)
    # Every pass that rewrites the file leaves a backup of it beside it, and the reconcile runs on every hook
    # event, so a file that stays stale would grow a copy per event without bound.  The newest few are kept:  the
    # last one is the file as it was before the last rewrite, which is what an owner needs to undo it.
    _prune_backups(path)
    answer = _last_json(out.getvalue()) or {}
    trust = str(answer.get("trust") or "")
    wrote = ""
    if (missing or stale) and trust:
        # The runtime needs the new entry trusted before it runs it, and that step is the owner's.  The
        # marker keeps the requirement visible, and the reconcile keeps running while it is there.
        wrote = trust
        try:
            _write_private(marker, (trust + "\n").encode("utf-8"), 0o600)
        except OSError:
            wrote = ""
    return {
        "platform": platform,
        "path": path,
        "missing": missing,
        "stale": stale,
        # The marker is there after this pass, whether it was there before or this pass wrote it:  the
        # owner's step is still the owner's.
        "trust_pending": bool(pending or wrote),
        "trust": trust or pending,
        "installed": answer,
    }


def install_main(argv: list[str], env: Mapping[str, str], stdout: TextIO) -> int:
    """`install --platform P [--location server|mac|aws] [--mac-ssh DEST] [--check | --remove]`: find the platform's
    adapter and run its installer.  `--mac-ssh` names the ssh destination of the Mac for a host that is not the Mac
    (SESSION_LETTER_MAC_SSH):  the hook command carries it, and an install without the flag keeps the one it finds.  An adapter with its own `install(options, env, stdout)` (a plugin directory, a
    bundle) is called as it is; one with an `INSTALL` (a JsonHookInstaller) gets `install_json_hooks`."""
    import argparse

    parser = argparse.ArgumentParser(prog=ENTRY + " install")
    parser.add_argument("--platform", required=True)
    parser.add_argument("--location", choices=LOCATIONS)
    parser.add_argument("--mac-ssh", default="")
    parser.add_argument("--registry-ssh", default="")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--remove", action="store_true")
    args = parser.parse_args(argv)
    if args.mac_ssh and not MAC_SSH_RE.fullmatch(args.mac_ssh):
        return _emit(stdout, {"error": "--mac-ssh must name an ssh destination"}, 2)
    if args.registry_ssh and (
        args.location != "aws" or not MAC_SSH_RE.fullmatch(args.registry_ssh)
    ):
        return _emit(
            stdout, {"error": "--registry-ssh needs an SSH destination and --location aws"}, 2
        )
    opts = InstallOptions(
        args.platform, args.location or "", args.check, args.remove, args.mac_ssh, args.registry_ssh
    )
    spec = load_spec(args.platform)
    adapter = load_adapter(args.platform)
    if spec is None:
        return _emit(stdout, {"error": "no adapter for the platform %r" % args.platform}, 2)
    if opts.location == "aws" and opts.location not in spec.locations:
        return _emit(stdout, {"error": "this platform does not run on AWS"}, 2)
    custom = getattr(adapter, "install", None)
    if callable(custom):
        return int(custom(opts, env, stdout))
    installer = getattr(adapter, "INSTALL", None)
    if not isinstance(installer, JsonHookInstaller):
        return _emit(stdout, {"error": "the %s adapter has no installer" % args.platform}, 2)
    return install_json_hooks(installer, opts, env, stdout)


# --------------------------------------------------------------------------------------------
# The command line
# --------------------------------------------------------------------------------------------

USAGE = (
    "usage: platform-letter {hook --platform P [--location L] [--registry-ssh DEST]\n"
    "                        | registry OP --platform P ...\n"
    "                        | show [--platform P] [--session-id S]\n"
    "                        | install --platform P [--location L] [--mac-ssh DEST | --registry-ssh DEST] [--check | --remove]\n"
    "                        | request [--session-id S] [--registry-ssh DEST]\n"
    "                        | gone [--platform P] [--location L] [--apply]\n"
    "                        | repair [--platform P] [--location L] [--force]\n"
    "                        | parent --platform P --session-id S [--app-id A] [--source SRC]\n"
    "                        | parent-ssh-gate\n"
    "                        | parent-key-line [--from SOURCE]}\n"
)


def _flags(argv: list[str], names: tuple[str, ...]) -> dict[str, str]:
    """`--name value` and `--name=value` for the given names; anything else is a ValueError."""
    out: dict[str, str] = {}
    i = 0
    while i < len(argv):
        word = argv[i]
        name, eq, value = word.partition("=")
        if name not in names:
            raise ValueError("unknown argument")
        if not eq:
            i += 1
            if i >= len(argv):
                raise ValueError("missing value")
            value = argv[i]
        out[name.lstrip("-")] = value
        i += 1
    return out


def main(
    argv: list[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    transport: Transport | None = None,
    program: str = "",
) -> int:
    """`program` is the name the command was run under when that is not this client's own (`simple-chat letter
    ...`):  a command line of the retired client that program was is read as that client meant it
    (`retired_argv`)."""
    argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if env is None else env
    stdin, stdout, stderr = stdin or sys.stdin, stdout or sys.stdout, stderr or sys.stderr
    if program:
        meant = retired_argv(program, argv, env)
        if meant is None:
            return 0  # the retired client's own off switch:  its hook does nothing
        argv = meant
        if argv and argv[0] not in ("-h", "--help"):
            through_wrapper(argv, env)
    if not argv or argv[0] in ("-h", "--help"):
        stdout.write(USAGE)
        return 0 if argv else 2
    if argv[0] == "registry-stdin":
        if len(argv) != 1:
            return _emit(stdout, {"error": "registry request refused"}, 2)
        return registry_stdin(stdin, stdout, env)
    if argv[0] in ("hook", "request"):
        for i, word in enumerate(argv):
            if word.startswith("--registry-ssh="):
                argv = [*argv[:i], "--registry-ssh", word.split("=", 1)[1], *argv[i + 1 :]]
                break
    if argv[0] in ("hook", "request") and "--registry-ssh" in argv:
        index = argv.index("--registry-ssh")
        try:
            transport = registry_ssh(argv[index + 1], env)
        except (IndexError, ValueError):
            return 0 if argv[0] == "hook" else 2
        argv = argv[:index] + argv[index + 2 :]
    if argv[0] == "hook":
        try:
            # A command line this hook cannot read (a retired flag) is a hook that does nothing and exits 0:  the hook
            # never blocks a chat.  Re-running `install` writes the current command.
            flags = _flags(argv[1:], ("--platform", "--location", "--mac-ssh"))
            if MAC_SSH_RE.fullmatch(flags.get("mac-ssh", "")):
                # The flag is the setting, for a hook file with no env block.  The process environment is kept
                # as the mapping it is (the registry API reads its own settings from that very object).
                if env is os.environ:
                    os.environ[ENV_MAC_SSH] = flags["mac-ssh"]
                else:
                    env = {**env, ENV_MAC_SSH: flags["mac-ssh"]}
            spec = load_spec(flags.get("platform", ""))
            if spec is None:
                stderr.write("platform-letter hook: no adapter for the platform\n")
                return 0
            if _text(env.get(ENV_RECONCILE, "1")) != "0":
                # The host's hook file is brought current here, so a row that gained an event is delivered
                # without a person running the installer.  A failure here is never a failure of the chat.
                try:
                    reconcile_hooks(flags.get("platform", ""), env)
                except Exception:  # noqa: BLE001 - a hook never blocks a chat
                    pass
            # A platform whose hook payload has no event name, or whose hook answers in a shape of its own
            # (Antigravity: an event inferred from the payload, an answer of injected steps), owns its entry:
            # `hook_main` takes what `hook` takes, minus the spec, and calls `hook` itself.
            own = getattr(load_adapter(flags.get("platform", "")), "hook_main", None)
            if callable(own):
                return int(
                    own(
                        env,
                        stdin,
                        stdout,
                        transport=transport,
                        location_flag=flags.get("location", ""),
                        stderr=stderr,
                    )
                )
            return hook(
                spec,
                env,
                stdin,
                stdout,
                transport=transport,
                location_flag=flags.get("location", ""),
                stderr=stderr,
            )
        except Exception as exc:  # noqa: BLE001 - the hook never blocks a chat
            stderr.write("platform-letter hook: %s\n" % type(exc).__name__)
            return 0
    if argv[0] == "registry":
        return registry_main(argv[1:], env=env, stdout=stdout)
    if argv[0] == "show":
        try:
            flags = _flags(argv[1:], ("--platform", "--session-id"))
        except ValueError:
            stderr.write(USAGE)
            return 2
        if "platform" not in flags:
            # No platform named:  the chat this shell runs in (or the one named), found by its note, as `request`
            # finds it.
            found = find_chat(env, flags.get("session-id", ""))
            if isinstance(found, str):
                return _emit(stdout, {"error": found}, 1)
            return show(found[0], ["--session-id", found[1]], env, stdout)
        spec = load_spec(flags.get("platform", ""))
        if spec is None:
            return _emit(stdout, {"error": "no adapter for the platform"}, 2)
        return show(
            spec,
            ["--session-id", flags["session-id"]] if "session-id" in flags else [],
            env,
            stdout,
        )
    if argv[0] == "install":
        return install_main(argv[1:], env, stdout)
    if argv[0] == "request":
        return request_main(argv[1:], env, stdout, transport=transport)
    if argv[0] == "parent":
        return parent_main(argv[1:], env, stdout)
    if argv[0] == "parent-key-line":
        return parent_key_line_main(argv[1:], stdout)
    if argv[0] == PARENT_GATE:
        # It takes no words of its own:  the question is in SSH_ORIGINAL_COMMAND, and anything else is refused.
        if argv[1:]:
            stderr.write("%s: that command is not allowed on this key\n" % PARENT_GATE)
            return PARENT_GATE_REFUSED
        return parent_ssh_gate_main(env, stdout, stderr)
    if argv[0] in ("gone", "sweep-archived"):  # the second is the verb's name before this client
        return gone_main(argv[1:], env, stdout, transport=transport)
    if argv[0] == "repair":
        return repair_main(argv[1:], env, stdout, transport=transport)
    if argv[0] == "reconcile":
        return reconcile_main(argv[1:], env, stdout, transport=transport)
    stderr.write(USAGE)
    return 2


if __name__ == "__main__":
    sys.exit(main())
