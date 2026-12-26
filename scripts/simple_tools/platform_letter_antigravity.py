"""Antigravity (the `agy` CLI, Antigravity.app and the Antigravity IDE; seat AG, on the Mac and on the server) on
`platform-letter` (AFC-564 / AFC-665, owner request Oct 29, 2026; updated Nov 8, 2026): an Operator session letter on
every interactive Antigravity conversation, with automatic `XX.G.H: Title` conversation renaming.  The library
(`platform_letter`) does the registering, the note and the retries; this file is what is Antigravity's own.

How `XX.G.H: Title` renaming works (`antigravity_rename`).  Antigravity's `AnnotationsManager` persists user-defined
conversation titles in `<product root>/annotations/<conversation_id>.pbtxt` (`title:"XX.G.H: Words"`) and syncs them with
`<product root>/conversation_summaries.db`.  Updating `conversation_summaries.db` alone does not last across turns because
`AnnotationsManager` overwrites the summary row from its annotation state; writing both `<product root>/annotations/<id>.pbtxt`
(preserving any other fields such as `last_user_view_time`) and `<product root>/conversation_summaries.db` (`title` and
`preview`, returning True only when a summary row actually matched) keeps the `"XX.G.H: Words"` prefix across turns on both
the server and the Mac.  When a brand-new conversation's `SessionStart` or first `PreInvocation` runs before Antigravity
inserts the summary row, the `.pbtxt` file is written immediately while the database update stays pending until `Stop`
(`turn`), which also re-stamps the letter if Antigravity's async auto-titler overwrote the title during the turn.  Because
Antigravity hooks can only return `injectSteps` (no native `sessionTitle` output field), out-of-band disk writes may not
refresh a running Electron/UI sidebar until the next view sync or restart.  When a person renames the chat with `/rename`,
the hook reads the stored title, keeps their words under the assigned letter, and sends the bare words to the Operator.

What Antigravity gives a hook (read from the hook documentation the agy binary embeds, and from live runs).
- A hook is a command in a named group of `~/.gemini/config/hooks.json`, which the CLI, the app and the IDE all load.
  It gets JSON on stdin and answers with JSON on stdout.  Every payload has `conversationId`, `workspacePaths`,
  `transcriptPath`, `artifactDirectoryPath` (`<product root>/brain/<id>`, where the root is `antigravity-cli`,
  `antigravity` or `antigravity-ide`), `modelName` and `lastUserInput`, and the hook's environment has
  `ANTIGRAVITY_CONVERSATION_ID`.  A sub-agent's conversation adds `parentConversationId`, `rootConversationId` and
  `agentName` (the hook proto's common fields); that part is read from the proto, not from a live sub-agent run.
- The payload does not name its event, so the event is told from its fields.  SessionStart carries only the common
  fields and fires once, when a new conversation takes its first prompt.  PreInvocation adds `invocationNum` and
  `initialNumSteps` and fires before every model call; `invocationNum` is 0 for the first call after a prompt, whether
  the conversation is new or resumed.  A resumed conversation (`--conversation`, `/resume`) gets no SessionStart.
  Stop adds `executionNum`, `terminationReason` and `fullyIdle`.  `UserPromptSubmit` and `SessionEnd` are never sent.
- So the hook is installed on SessionStart (register, tell the chat its letter), PreInvocation (the first call of a
  prompt: register a conversation the hook has not seen, such as one that was resumed from before the install, put the
  Operator's title words right, mark the chat seen), and Stop (`turn`: retry a pending summary-row write after row
  creation, put the letter back if Antigravity auto-titled the chat during the turn, and report touched issues).  A later
  model call of the same prompt has nothing to do, and `scripts/platform-letter` answers `{}` for it from the payload text
  before it starts the Python 3.11 re-run or imports the library (`normalize` below turns the same payload away if that
  quick check lets it through).  Such a call costs a process start and a read of standard input, where the import alone
  costs 30 to 60 ms more, and a tool loop makes dozens of them.  Nothing is closed on an end: a closed conversation can be
  resumed, and the library's 36 hour sweep frees the letters of idle ones.
- The answer that works is `{"injectSteps": [{"systemMessage": {"systemMessage": "<text>"}}]}`: agy stores it as a
  step of the conversation ("The following system message was injected by a SessionStart hook"), so the model has it
  for the rest of the conversation.  The documented `metadata.user_markdown` does not work in agy 1.4.10: given an
  object protojson refuses it, given a string the hook caller panics ("cannot convert string to message").  agy logs
  either and goes on without the step, so a bad answer never stops a chat.

Who takes a letter.  An interactive conversation, found from the process that runs the hook: the `agy` process's
arguments say whether it is a one-shot `agy -p "prompt"` run (headless: no letter) or a TUI or a long-lived
`--input-format stream-json` bridge (a chat).  The app and the IDE have no `agy` process, so their conversations are
chats.  A conversation with `parentConversationId` is a sub-thread: it takes the pair after its parent's.  A session a
launcher started never does (the library checks AGENT_LAUNCHER and AGENT_LAUNCH_SEAT).

Python 3.11+, standard library only.
"""

from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any, TextIO

from . import platform_letter as PL

PLATFORM = "antigravity"
SEAT = "AG"
SOURCE = "antigravity-letter-hook"
DISPLAY = "Antigravity"

ENV_CONVERSATION = "ANTIGRAVITY_CONVERSATION_ID"
HOOKS_FILE = os.path.join(".gemini", "config", "hooks.json")
GROUP = "session-letter"
HOOK_TIMEOUTS = {"SessionStart": 20, "PreInvocation": 15, "Stop": 15}
STORE_PRODUCTS = ("antigravity-cli", "antigravity")

STORE_WAIT = 0.5  # seconds to wait for a locked summaries database before reading nothing
PS = "/bin/ps"
PS_WAIT = 2.0
PROCESS_HOPS = (
    4  # how far up from the hook the `agy` process is looked for (the hook runs under `sh -c`)
)
AGY_NAMES = ("agy",)

# Fields that only Stop carries (the end of a turn).
STOP_EVENT_FIELDS = (
    "executionNum",
    "terminationReason",
    "fullyIdle",
)
# Fields that only the events this adapter ignores carry: PostInvocation and the tool events.
OTHER_EVENT_FIELDS = (
    "modelOutput",
    "modelThinking",
    "toolCall",
    "stepIdx",
)
PRINT_FLAGS = ("-p", "--print", "--prompt")
INTERACTIVE_PROMPT_FLAGS = ("-i", "--prompt-interactive")


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


# --------------------------------------------------------------------------------------------
# The payload: which event, and which conversation
# --------------------------------------------------------------------------------------------


def normalize(data: Mapping[str, Any]) -> dict[str, Any] | None:
    """The library's view of an agy hook payload, or None for a payload this adapter does not act on.

    agy names no event, so it is told from the fields: a payload with `executionNum`, `terminationReason` or
    `fullyIdle` is Stop; a payload with `initialNumSteps` or `invocationNum` is PreInvocation, and only its first
    model call (`invocationNum` 0, or absent where an encoder leaves a zero out) is a prompt; a payload with a
    field of another event (PostInvocation, a tool) is none of ours; a payload with only the common fields is
    SessionStart."""
    cid = _text(data.get("conversationId"))
    if not cid or any(key in data for key in OTHER_EVENT_FIELDS):
        return None
    if any(key in data for key in STOP_EVENT_FIELDS):
        event = "Stop"
    elif "invocationNum" in data or "initialNumSteps" in data:
        number = data.get("invocationNum") or 0
        if isinstance(number, bool) or not isinstance(number, int) or number != 0:
            return None  # a later model call of the same prompt
        event = "PreInvocation"
    else:
        event = "SessionStart"
    return dict(
        data, hook_event_name=event, session_id=cid, prompt=_text(data.get("lastUserInput"))
    )


# --------------------------------------------------------------------------------------------
# Who runs the hook (interactive or one-shot)
# --------------------------------------------------------------------------------------------


def process_row(pid: int) -> tuple[int, list[str]]:
    """(the parent pid, the argument words) of a process, or (0, []) when ps cannot say.  `ps` joins the arguments
    with spaces, so a word that held a space is several words; the flag scan below allows for that."""
    try:
        proc = subprocess.run(
            [PS, "-o", "ppid=,args=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=PS_WAIT,
            stdin=subprocess.DEVNULL,
            env=PL.child_process_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return 0, []
    words = proc.stdout.split() if proc.returncode == 0 else []
    if len(words) < 2 or not words[0].isdigit():
        return 0, []
    return int(words[0]), words[1:]


def _windows_agy_arguments(pid: int, hops: int, stderr: TextIO | None) -> list[str]:
    """Only ask about this hook's ancestors.  Return mode flags, never the prompt."""
    root = os.environ.get("SystemRoot", "")
    if not os.path.isabs(root) or pid <= 1 or hops < 1:
        return []
    shell = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    # Keep command lines inside the query.  Quoted prompt text is a single
    # token, so words like '--input-format' within a prompt are not flags.
    query = r"""
$ErrorActionPreference = 'Stop'
$id = %d
for ($i = 0; $i -lt %d -and $id -gt 1; ++$i) {
    $row = Get-CimInstance Win32_Process -Filter "ProcessId=$id" -Property Name,ParentProcessId
    if (!$row) { break }
    if ($row.Name -eq 'agy.exe') {
        $line = (Get-CimInstance Win32_Process -Filter "ProcessId=$id" -Property CommandLine).CommandLine
        if (!$line) { break }
        'agy'
        foreach ($part in [regex]::Matches($line, '(?:[^\s"]|"(?:\\.|[^"\\])*")+')) {
            $word = $part.Value.Trim('"')
            if ($word -cmatch '^(-p|--print|--prompt|-i|--prompt-interactive)(?:=|$)') { $Matches[1] }
            elseif ($word -cin @('--input-format','stream-json','--input-format=stream-json')) { $word }
        }
        break
    }
    $id = $row.ParentProcessId
}
""" % (pid, min(hops, PROCESS_HOPS))
    try:
        proc = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", query],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=PS_WAIT,
            env={"SystemRoot": root, "PATH": os.path.join(root, "System32")},
        )
    except subprocess.TimeoutExpired:
        failure = "timed out (124)"
    except FileNotFoundError:
        failure = "PowerShell executable missing (127)"
    except (OSError, subprocess.SubprocessError, UnicodeError):
        failure = "could not run"
    else:
        if proc.returncode == 0:
            words = proc.stdout.split()
            return words if words[:1] == ["agy"] else []
        failure = "failed (exit %d)" % proc.returncode
    try:
        (stderr if stderr is not None else sys.stderr).write(
            "platform-letter: Antigravity Windows ancestor probe %s\n" % failure
        )
    except (OSError, ValueError):
        pass
    return []


def agy_arguments(pid: int | None = None, hops: int = PROCESS_HOPS, *, stderr: TextIO | None = None) -> list[str]:
    """The arguments of the `agy` process that runs this hook, or [] when none is found within `hops` parents (the
    app and the IDE run hooks from a language server, not from `agy`)."""
    pid = os.getppid() if pid is None else pid
    if sys.platform == "win32":
        return _windows_agy_arguments(pid, hops, stderr)
    for _ in range(hops):
        if pid <= 1:
            return []
        parent, words = process_row(pid)
        if words and os.path.basename(words[0]) in AGY_NAMES:
            return words
        pid = parent
    return []


def one_shot(words: list[str]) -> bool:
    """True for `agy -p "prompt"` (also --print and --prompt): a single prompt run, never a chat.  A print run that
    reads its prompts from stdin (`--input-format stream-json`) is a bridge that stays up for many turns, so it is a
    chat.  The words after -i are that flag's prompt and are not scanned for flags."""
    printing = streaming = False
    i = 1
    while i < len(words):
        name, eq, value = words[i].partition("=")
        if name in INTERACTIVE_PROMPT_FLAGS:
            break
        if name in PRINT_FLAGS:
            printing = True
        elif name == "--input-format":
            streaming = (
                value if eq else (words[i + 1] if i + 1 < len(words) else "")
            ) == "stream-json"
        i += 1
    return printing and not streaming


def antigravity_kind(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
    """ "headless" for a one-shot `agy -p` run (and the sub-agents inside it), "subagent" for a conversation another
    one started, else "chat".  Windows supports verified CLI sessions only."""
    return _kind(payload, env, _is_headless(agy_arguments()))


def _is_headless(words: list[str]) -> bool:
    return (sys.platform == "win32" and not words) or one_shot(words)


def _kind(payload: Mapping[str, Any], env: Mapping[str, str], headless: bool) -> str:
    if headless:
        return "headless"
    return "subagent" if antigravity_parent(payload, env) else "chat"


# --------------------------------------------------------------------------------------------
# The title and lineage agy stores (read only)
# --------------------------------------------------------------------------------------------


def _home(env: Mapping[str, str] | None = None) -> str:
    return PL.profile_home(env if env is not None else os.environ)


def summaries_db(payload: Mapping[str, Any], env: Mapping[str, str] | None = None) -> str:
    """The summaries database of the product that runs the conversation, from its artifact directory
    (`<product root>/brain/<id>`), or "" when the payload does not say or the product keeps none (the IDE)."""
    root = _direct_root(payload, env)
    if not root:
        return ""
    path = os.path.join(root, "conversation_summaries.db")
    return path if os.path.isfile(path) and not os.path.islink(path) else ""


def candidate_dbs(payload: Mapping[str, Any], env: Mapping[str, str] | None = None) -> list[str]:
    """The summaries databases to consult for `payload`: the one its `artifactDirectoryPath` names first, then the
    host's `~/.gemini/antigravity-cli` and `~/.gemini/antigravity` stores when `HOME` is set."""
    found: list[str] = []
    direct = summaries_db(payload, env)
    if direct:
        found.append(direct)
    home = _home(env)
    if home:
        for product in STORE_PRODUCTS:
            cand = os.path.join(home, ".gemini", product, "conversation_summaries.db")
            if cand not in found and os.path.isfile(cand) and not os.path.islink(cand):
                found.append(cand)
    return found


def antigravity_parent(payload: Mapping[str, Any], env: Mapping[str, str] | None = None) -> str:
    """The parent conversation's native id, from `parentConversationId` in the payload or `parent_conversation_id` in
    the summaries database."""
    direct = _text(payload.get("parentConversationId"))
    if direct:
        return direct
    cid = _text(payload.get("conversationId")) or _text(payload.get("session_id"))
    if not cid:
        return ""
    for db in candidate_dbs(payload, env):
        try:
            conn = sqlite3.connect("%s?mode=ro" % Path(db).as_uri(), uri=True, timeout=STORE_WAIT)
            try:
                row = conn.execute(
                    "SELECT parent_conversation_id FROM conversation_summaries WHERE conversation_id = ?",
                    (cid,),
                ).fetchone()
            finally:
                conn.close()
        except (sqlite3.Error, OSError, ValueError):
            continue
        if row and isinstance(row[0], str) and row[0].strip():
            return row[0].strip()
    return ""


def antigravity_chat_payload(sid: str) -> Mapping[str, Any]:
    """The start payload a conversation's own SessionStart would carry, so the library can enroll a parent that
    holds no live registration before its sub-agent."""
    return {
        "hook_event_name": "SessionStart",
        "session_id": sid,
        "conversationId": sid,
        "source": "startup",
    }


def stored_title(payload: Mapping[str, Any], env: Mapping[str, str] | None = None) -> str:
    """The conversation's title as agy shows it in `/resume` (its own, or the one it generated), "" when unknown.

    When the primary title carries an Operator letter prefix (`XX.G.H: `), verifies that every targeted store that knows
    `cid` agrees on the title, so partial multi-store write failures continue retrying until all stores converge.  The
    database is opened read only and never written: a hook runs inside a CLI that owns it."""
    cid = _text(payload.get("conversationId")) or _text(payload.get("session_id"))
    if not cid:
        return ""
    first_title = ""
    for db in candidate_dbs(payload, env):
        try:
            conn = sqlite3.connect("%s?mode=ro" % Path(db).as_uri(), uri=True, timeout=STORE_WAIT)
            try:
                row = conn.execute(
                    "SELECT title FROM conversation_summaries WHERE conversation_id = ?", (cid,)
                ).fetchone()
            finally:
                conn.close()
        except (sqlite3.Error, OSError, ValueError):
            continue
        if row and isinstance(row[0], str) and PL.tidy(row[0]):
            first_title = PL.tidy(row[0])
            break
    if not first_title:
        return ""
    if PL.LETTER_PREFIX.match(first_title):
        for r in candidate_roots(payload, env):
            if _root_knows_conversation(r, cid):
                db = os.path.join(r, "conversation_summaries.db")
                if os.path.isfile(db):
                    try:
                        conn = sqlite3.connect(
                            "%s?mode=ro" % Path(db).as_uri(), uri=True, timeout=STORE_WAIT
                        )
                        try:
                            row = conn.execute(
                                "SELECT title FROM conversation_summaries WHERE conversation_id = ?",
                                (cid,),
                            ).fetchone()
                        finally:
                            conn.close()
                    except (sqlite3.Error, OSError, ValueError):
                        return ""
                    if row is None or PL.tidy(row[0]) != first_title:
                        return ""
    return first_title


_TITLE_PBTXT_RE = re.compile(r'(?<![A-Za-z0-9_.-])title:\s*"(?:\\.|[^"\\])*"')
_SAFE_CID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _direct_root(payload: Mapping[str, Any], env: Mapping[str, str] | None = None) -> str:
    """The Antigravity product root named by `artifactDirectoryPath` (`<root>/brain/<id>`), when it exists.

    Confines `<root>` safely under `HOME/.gemini/antigravity*` and rejects symlinks to prevent path traversal."""
    art = _text(payload.get("artifactDirectoryPath"))
    if not art or not os.path.isabs(art) or os.path.islink(art):
        return ""
    brain = os.path.dirname(art)
    if not brain or os.path.basename(brain) != "brain" or os.path.islink(brain):
        return ""
    root = os.path.dirname(brain)
    if not root or os.path.islink(root) or not os.path.isdir(root):
        return ""
    home = _home(env)
    if not home:
        return ""
    gemini = os.path.join(home, ".gemini")
    if os.path.islink(gemini) or not os.path.isdir(gemini):
        return ""
    base = os.path.realpath(gemini)
    real = os.path.realpath(root)
    if not os.path.basename(real).startswith("antigravity"):
        return ""
    if os.path.dirname(real) != base:
        return ""
    try:
        if os.path.commonpath([real, base]) != base:
            return ""
    except ValueError:
        return ""
    return root


def candidate_roots(payload: Mapping[str, Any], env: Mapping[str, str] | None = None) -> list[str]:
    """The Antigravity product roots (`<root>/brain/<id>` first, then `~/.gemini/<product>`) that exist on disk."""
    roots: list[str] = []
    direct = _direct_root(payload, env)
    if direct:
        roots.append(direct)
    home = _home(env)
    if home:
        for product in STORE_PRODUCTS:
            cand = os.path.join(home, ".gemini", product)
            if cand not in roots and os.path.isdir(cand) and not os.path.islink(cand):
                roots.append(cand)
    return roots


def _root_knows_conversation(root: str, cid: str) -> bool:
    """True when `root` already holds metadata or a summary row for `cid`."""
    if (
        os.path.isfile(os.path.join(root, "annotations", "%s.pbtxt" % cid))
        or os.path.isdir(os.path.join(root, "brain", cid))
        or os.path.isfile(os.path.join(root, "conversations", "%s.db" % cid))
        or os.path.isfile(os.path.join(root, "conversations", "%s.pb" % cid))
    ):
        return True
    db = os.path.join(root, "conversation_summaries.db")
    if not os.path.isfile(db):
        return False
    try:
        conn = sqlite3.connect("%s?mode=ro" % Path(db).as_uri(), uri=True, timeout=STORE_WAIT)
        try:
            row = conn.execute(
                "SELECT 1 FROM conversation_summaries WHERE conversation_id = ? LIMIT 1",
                (cid,),
            ).fetchone()
            return row is not None
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError):
        return False


def _update_summary_title(db: str, cid: str, title: str) -> bool:
    """Update `title` (and `preview` when present) for `cid` in `conversation_summaries.db`.

    Uses a single non-blocking attempt (`timeout=0`), returning True only when a row actually matched
    (`rowcount > 0`).  Lock contention returns False immediately so the hook never stalls, and `Stop` retries."""
    try:
        conn = sqlite3.connect(db, timeout=0)
        try:
            cols = {
                str(r[1])
                for r in conn.execute("PRAGMA table_info(conversation_summaries)").fetchall()
            }
            if "conversation_id" not in cols or "title" not in cols:
                return False
            with conn:
                if "preview" in cols:
                    cur = conn.execute(
                        "UPDATE conversation_summaries SET title = ?, preview = ?"
                        " WHERE conversation_id = ?",
                        (title, title, cid),
                    )
                else:
                    cur = conn.execute(
                        "UPDATE conversation_summaries SET title = ? WHERE conversation_id = ?",
                        (title, cid),
                    )
            return cur.rowcount > 0
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return False


def _write_annotation_title(root: str, cid: str, title: str) -> bool:
    """Write `title:"<escaped>"` into `<root>/annotations/<cid>.pbtxt`, preserving any other fields."""
    ann_dir = os.path.join(root, "annotations")
    path = os.path.join(ann_dir, "%s.pbtxt" % cid)
    escaped = title.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    field_text = 'title:"%s"' % escaped
    existing = ""
    try:
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                existing = fh.read()
    except OSError:
        existing = ""
    if existing and _TITLE_PBTXT_RE.search(existing):
        updated = _TITLE_PBTXT_RE.sub(lambda _: field_text, existing, count=1)
    elif existing.strip():
        updated = "%s  %s" % (field_text, existing.lstrip())
    else:
        updated = field_text
    tmp = ""
    try:
        os.makedirs(ann_dir, mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=ann_dir, prefix=".ann-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(updated)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        return True
    except OSError:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False


def antigravity_rename(request: PL.TitleRequest) -> bool:
    """Put the lettered title (`XX.G.H: Words`) on the conversation in `<root>/annotations/<cid>.pbtxt` and
    `<root>/conversation_summaries.db` so Antigravity's `AnnotationsManager` and `/resume` picker keep it.

    Targets the conversation's own product root (`artifactDirectoryPath`) plus any other product root that already
    holds metadata for `cid`, avoiding orphan `.pbtxt` files in unrelated stores.  When a targeted store has
    `conversation_summaries.db`, returns True only if the annotation write AND a matching summary-row UPDATE
    (`rowcount > 0`) succeeded, so a start/prompt that raced row creation stays pending until `Stop` retries it."""
    cid = _text(request.session_id)
    title = PL.tidy(request.title)
    if not cid or not title or not _SAFE_CID_RE.fullmatch(cid):
        return False
    roots = candidate_roots(request.data, request.env)
    if not roots:
        return False
    direct = _direct_root(request.data, request.env)
    if direct:
        target_roots = [direct] + [
            r for r in roots if r != direct and _root_knows_conversation(r, cid)
        ]
    else:
        known = [r for r in roots if _root_knows_conversation(r, cid)]
        target_roots = known or roots
    all_ok = bool(target_roots)
    for root in target_roots:
        ann_ok = _write_annotation_title(root, cid, title)
        root_ok = ann_ok
        db = os.path.join(root, "conversation_summaries.db")
        if os.path.isfile(db):
            root_ok = _update_summary_title(db, cid, title) and root_ok
        all_ok = all_ok and root_ok
    return all_ok


# The repair pass (`platform_letter.repair_unlettered`) asks for the conversations still showing the "??: "
# placeholder:  at most this many, only ones whose last change is old enough that their own start hook has finished
# (a brand-new "??" can be its start in flight), never a killed one, and none untouched for over a week.
UNLETTERED_SCAN = 20
UNLETTERED_ROWS = (
    200  # the rows one store read takes, newest first, before the age window is applied
)
UNLETTERED_MIN_AGE_SECONDS = 900
UNLETTERED_MAX_AGE_SECONDS = 7 * 86400


def _stored_time(value: object) -> float | None:
    """A store timestamp in seconds, or None:  the ISO strings `last_modified_time` holds
    ("2026-11-12 02:02:54.017305+00:00"), or the numbers `updated_at`/`created_at` hold
    (seconds, or milliseconds past 1e12), as the catalog's reader treats them."""
    if isinstance(value, bool) or not value:
        return None
    if isinstance(value, (int, float)):
        stamp = float(value)
        if stamp > 1e12:
            stamp /= 1000.0
        return stamp if stamp > 0 else None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        when = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.timestamp()


def antigravity_unlettered_sessions(env: Mapping[str, str]) -> list[str] | None:
    """This host's conversations whose title still carries the "??: " placeholder, newest first, for the repair a
    conversation's start sets off (`platform_letter.repair_after_start`).  Read from each summaries database the
    host keeps (`candidate_dbs`), read only with a short wait for a lock;  a store that cannot be read, or a time
    that cannot be parsed, leaves its conversations out, and no store at all answers None.  Each conversation's
    title is read again in its own replayed start before anything changes."""
    dbs = candidate_dbs({}, env)
    if not dbs:
        return None
    now = time.time()
    found: list[tuple[float, str]] = []
    for db in dbs:
        try:
            conn = sqlite3.connect("%s?mode=ro" % Path(db).as_uri(), uri=True, timeout=STORE_WAIT)
            try:
                # The stores this host keeps do not all share one schema (the catalog's own
                # reader of this table discovers its columns for the same reason):  a store
                # without the columns one query names would raise and answer no sessions
                # from that store at all (Kody, PR 2307).
                cols = {
                    str(r[1])
                    for r in conn.execute("PRAGMA table_info(conversation_summaries)").fetchall()
                }
                if "conversation_id" not in cols:
                    continue
                time_col = next(
                    (
                        name
                        for name in ("last_modified_time", "updated_at", "created_at")
                        if name in cols
                    ),
                    "",
                )
                if not time_col:
                    continue
                killed_where = " AND killed = 0" if "killed" in cols else ""
                rows = conn.execute(
                    f"SELECT conversation_id, {time_col} FROM conversation_summaries"
                    f" WHERE title LIKE '??: %'{killed_where}"
                    f" ORDER BY {time_col} DESC LIMIT ?",
                    (UNLETTERED_ROWS,),
                ).fetchall()
            finally:
                conn.close()
        except (sqlite3.Error, OSError, ValueError):
            continue
        for cid, modified in rows:
            when = _stored_time(modified)
            if not isinstance(cid, str) or not _SAFE_CID_RE.fullmatch(cid) or when is None:
                continue
            if UNLETTERED_MIN_AGE_SECONDS <= now - when <= UNLETTERED_MAX_AGE_SECONDS:
                found.append((when, cid))
    seen: set[str] = set()
    out: list[str] = []
    for _, cid in sorted(found, reverse=True):
        if cid not in seen:
            seen.add(cid)
            out.append(cid)
    return out[:UNLETTERED_SCAN]


SPEC = PL.PlatformSpec(
    platform=PLATFORM,
    seat=SEAT,
    source=SOURCE,
    display=DISPLAY,
    session_id=PL.either(
        PL.from_payload("session_id", "conversationId"), PL.from_env(ENV_CONVERSATION)
    ),
    parent_id=antigravity_parent,
    kind=antigravity_kind,
    current_title=stored_title,
    stored_title=stored_title,
    events={"SessionStart": "start", "PreInvocation": "prompt", "Stop": "turn"},
    close_reasons=(),
    quiet_events=("Stop",),
    chat_payload=antigravity_chat_payload,
    unlettered_sessions=antigravity_unlettered_sessions,
    title_writer=antigravity_rename,
    output="json",
    locations=PL.LOCATIONS,
    hook_budget=PL.tightest_budget(HOOK_TIMEOUTS),
)


# --------------------------------------------------------------------------------------------
# The hook: the library's answer, as injected steps
# --------------------------------------------------------------------------------------------


def _note(env: Mapping[str, str], sid: str) -> dict[str, Any]:
    try:
        with open(PL.note_path(env, SEAT, sid), encoding="utf-8") as fh:
            note = json.load(fh)
    except (OSError, ValueError):
        return {}
    return note if isinstance(note, dict) else {}


def message_for(body: Mapping[str, Any], env: Mapping[str, str], sid: str) -> str:
    """The text of the injected step for one library answer.  A letter is told with what is true of Antigravity: the
    chat is addressed by it, and its title starts with the letter.  Any other line (no letter yet, another seat's) is
    the library's own."""
    context = _text(body.get("context"))  # not `tidy`: the library's sentence gaps stay as they are
    label = _text(body.get("label"))
    head, mark, tail = context.partition("Operator session letter:")
    if not (label and mark):
        return context
    note = _note(env, sid)
    gen = note.get("generation") or 1
    location = note.get("location")
    if not location:
        if ", on the AWS." in tail:
            location = "aws"
        elif ", on the server." in tail:
            location = "server"
    where = {"aws": "AWS", "server": "server"}.get(location, "Mac")
    ref = "%s %s%s" % (
        DISPLAY,
        label,
        " (gen %d)" % gen if isinstance(gen, int) and gen > 1 else "",
    )
    # The whole identity the hook's title carries (AFC-974):  the note's location, else the one the line names.
    located = dict(note, location=location or "")
    # Rendered copy: a sentence gap is U+00A0 plus a space.
    return (
        '%sOperator session letter: %s, on the %s.  This chat is addressed as "@**%s** %s", and its title '
        'starts with "%s"; keep that prefix if the chat is renamed.'
        % (head, ref, where, DISPLAY, label, PL.note_prefix(located, label))
    )


def injection(text: str, env: Mapping[str, str], sid: str) -> dict[str, Any]:
    """The hook's answer for what the library printed: injected steps with the context line, or an empty object."""
    answer = PL._last_json(text)
    body = answer.get("platform_letter") if answer else None
    if not isinstance(body, dict):
        return {}
    message = message_for(body, env, sid)
    if not message:
        return {}
    return {"injectSteps": [{"systemMessage": {"systemMessage": message}}]}


def hook_main(
    env: Mapping[str, str],
    stdin: TextIO,
    stdout: TextIO,
    *,
    transport: PL.Transport | None = None,
    location_flag: str = "",
    stderr: TextIO | None = None,
    now: float | None = None,
    platform: str = sys.platform,
) -> int:
    """`platform-letter hook --platform antigravity`: always exit 0 and always one JSON object on stdout (agy reads an
    answer from every hook), `{}` when there is nothing to inject."""
    answer: dict[str, Any] = {}
    try:
        data = normalize(PL.read_hook_input(stdin))
        if data is not None:
            @cache
            def hook_is_headless() -> bool:
                # The live process is shared by the scope check and any parent enrollment.
                return _is_headless(agy_arguments(stderr=stderr))

            def hook_kind(payload: Mapping[str, Any], context: Mapping[str, str]) -> str:
                return _kind(payload, context, hook_is_headless())

            printed = io.StringIO()
            PL.hook(
                replace(SPEC, kind=hook_kind),
                env,
                io.StringIO(json.dumps(data)),
                printed,
                now=now,
                platform=platform,
                transport=transport,
                location_flag=location_flag,
                stderr=stderr,
            )
            answer = injection(printed.getvalue(), env, data["session_id"])
    except Exception as exc:  # noqa: BLE001 - the hook never blocks a chat
        try:
            (stderr or sys.stderr).write("platform-letter hook: %s\n" % type(exc).__name__)
        except (OSError, ValueError):
            pass
        answer = {}
    stdout.write(json.dumps(answer) + "\n")
    return 0


# --------------------------------------------------------------------------------------------
# Installing the hook group
# --------------------------------------------------------------------------------------------


def entry(command: str, timeout: int, event: str) -> dict[str, Any]:
    """One handler in agy's shape: SessionStart, PreInvocation and Stop take a flat list of handlers, with no matcher."""
    return {"type": "command", "command": command, "timeout": timeout}


INSTALL = PL.JsonHookInstaller(
    path=HOOKS_FILE,
    events=HOOK_TIMEOUTS,
    locate=PL.named_group(GROUP, enabled=True),
    build=entry,
    trust="",
)


def _load(path: str) -> dict[str, Any] | None:
    """hooks.json as an object, or None when it cannot be read as one."""
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _save(path: str, doc: Mapping[str, Any]) -> str:
    """Rewrite hooks.json with `doc`, after a backup (the name is returned), keeping the file's mode."""
    mode = os.stat(path).st_mode & 0o777
    backup = PL._backup(path)
    tmp = path + ".letter.tmp"
    PL._write_private(
        tmp, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"), mode
    )
    os.replace(tmp, path)
    return backup


def prune_group(path: str) -> bool:
    """Take this adapter's group out of hooks.json once nothing is left in it but `enabled`, after a backup.  The
    group is this adapter's own, so removing it is part of removing the hooks; any group with another key stays."""
    doc = _load(path)
    group = doc.get(GROUP) if doc else None
    if doc is None or not isinstance(group, dict) or set(group) - {"enabled"}:
        return False
    del doc[GROUP]
    _save(path, doc)
    return True


def _switched_off(value: object) -> bool:
    """`"enabled": false`, and the 0 a hand edit may leave for it;  a missing key or null is on."""
    return value is False or (isinstance(value, int) and not isinstance(value, bool) and value == 0)


def enable_group(path: str) -> str:
    """Switch the group back on when it is off (`"enabled": false`, which is how a person or agy turns a group off, and
    agy then runs none of its hooks), after a backup.  Returns the backup's name, or "" when the group was on or absent.
    Installing is asking for the hooks to run, so it undoes the switch, as the lane-guard installer does for its own
    group; any other hook in the group is switched back on with it."""
    doc = _load(path)
    group = doc.get(GROUP) if doc else None
    if doc is None or not isinstance(group, dict) or not _switched_off(group.get("enabled")):
        return ""
    group["enabled"] = True
    return _save(path, doc)


def command_path(home: str) -> str:
    """Where the hook command this adapter writes lives: the host's own `platform-letter`."""
    if sys.platform == "win32":
        return PL.checkout_script()
    return os.path.join(home, ".local", "bin", PL.ENTRY)


def unrunnable(path: str) -> str:
    """Why `path` cannot be run as a hook command ("does not exist", "is not executable"), or "" when it can.  A link
    that points nowhere is not a file."""
    if not os.path.isfile(path):
        return "does not exist"
    if sys.platform == "win32":
        # The isolated interpreter opens this file as a script.  A Windows
        # file association and the Unix executable bit are irrelevant.
        if not os.path.isfile(sys.executable):
            return "has no Python interpreter"
        return "" if os.access(path, os.R_OK) else "is not readable"
    if not os.access(path, os.X_OK):
        return "is not executable"
    return ""


def hook_problems(path: str) -> list[str]:
    """What keeps the hooks that are installed in hooks.json from running: the group switched off, or a hook command
    that is not there (agy would run it before every model call, and fail).  Empty when all is well, and when nothing is
    installed (the installer's own answer says that)."""
    doc = _load(path)
    group = doc.get(GROUP) if doc else None
    if not isinstance(group, dict):
        return []
    problems = []
    if _switched_off(group.get("enabled")):
        problems.append(
            'the "%s" group is switched off ("enabled": false), so agy runs none of its hooks'
            % GROUP
        )
    used: dict[str, list[str]] = {}  # each command that is installed, with the events that run it
    for event in HOOK_TIMEOUTS:
        entries = group.get(event)
        for item in entries if isinstance(entries, list) else []:
            words = PL.installed_command(item, PLATFORM)
            if words:
                used.setdefault(words[0], []).append(event)
    for command, events in used.items():
        why = unrunnable(command)
        if why:
            problems.append("the hook command %s %s (%s)" % (command, why, ", ".join(events)))
    return problems


def install(options: PL.InstallOptions, env: Mapping[str, str], stdout: TextIO) -> int:
    """`platform-letter install --platform antigravity [--check | --remove]`: the `session-letter` group of
    ~/.gemini/config/hooks.json, next to the groups already there, which are never touched.  `--remove` drops the
    group when its last handler is gone.  agy reads the file when a session starts, so a session that is already
    running is not changed (not checked).

    The hooks have to be able to run, and the installer says so rather than report a file that is merely well formed.
    An install writes nothing (exit 2) while the command it would write is not there, because agy would run a missing
    command before every model call; it switches the group on if it is off.  `--check` adds `problems` and `healthy`
    to the answer, and exits 1 for a group that is off or a command that is missing; `current` then reads false for
    every event, since a healthy install is not what is there.  `--remove` needs neither."""
    home = _home(env)
    path = os.path.join(home, HOOKS_FILE)
    command = command_path(home)
    if not (options.check or options.remove):
        why = unrunnable(command)
        if why:
            return PL._emit(
                stdout,
                {
                    "platform": PLATFORM,
                    "changed": [],
                    "path": path,
                    "error": "nothing written: the hook command %s %s.  Check the shared "
                    "client installation and the Python interpreter." % (command, why),
                },
                2,
            )
    printed = io.StringIO()
    code = PL.install_json_hooks(INSTALL, options, env, printed)
    answer = PL._last_json(printed.getvalue()) or {}
    if options.remove:
        if answer.get("changed") and prune_group(path):
            answer["removed_group"] = GROUP
    elif options.check:
        problems = hook_problems(path)
        if problems:
            answer["problems"] = problems
            answer["current"] = {event: False for event in HOOK_TIMEOUTS}
            code = code or 1
        answer["healthy"] = not problems and code == 0
    elif code == 0:
        backup = enable_group(path)
        if backup:
            answer["enabled_group"] = GROUP
            answer["enable_backup"] = backup
    return PL._emit(stdout, answer, code)
