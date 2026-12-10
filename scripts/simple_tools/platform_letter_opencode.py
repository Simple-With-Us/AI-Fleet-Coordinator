"""OpenCode on `platform-letter` (AFC-564, owner request Oct 29, 2026): an Operator session letter, and the title
"XX: Title", on every OpenCode chat, on the Mac (OpenCode.app and its CLI) and on the server.  The library
(`platform_letter`) does the registering, the note, the retries and the title flow; this file is what is OpenCode's
own, and `opencode_letter_plugin/index.js` is the part that runs inside OpenCode.

How it fits together.
- OpenCode has no hook file.  Its extension point is a plugin, listed in the `plugins` array of
  `~/.config/opencode/opencode.json`.  The plugin watches the chat's events (created, prompt, renamed, archived,
  unarchived, deleted) and runs `platform-letter hook --platform opencode` with each as JSON on stdin:
  `{"event": "start" | "prompt" | "rename" | "end", "session_id", "parent_session_id", "title", "prompt", "source",
  "reason"}`.  The spec's output is `json`, so the hook answers with one line, `{"platform_letter": {"label", "title",
  ...}}`, and the plugin writes that `title` to the chat with OpenCode's own session update.  Everything about letters
  (the Operator's registry, the note, the ten minute retry, the touch every half hour, the secret scan of a title)
  stays in the library, exactly as for the platforms that have a hook file.
- A chat another chat started (OpenCode's `task` tool makes one, with a `parentID`) is a sub-thread: the plugin sends
  its parent's session id, the Operator gives it the pair after the parent's (parent CC, child CD), and the parent goes
  first: it is started when the plugin has not seen it, waited for when its own hook is still running, and asked once
  more when that hook did not answer.  A chat that is archived closes its registration (its pair is free again);
  unarchiving it registers it again, and deleting it closes it for good.
- A fork (`session.forked`: OpenCode copies the other chat's title, letter and all, and gives the fork no parent) is a
  main chat of its own, started with the source `fork`: its words are kept and the other chat's letter is not.
- A chat the plugin sees at its creation waits a moment (1.5 seconds) for its first prompt or for a title the client
  gives it, and is then titled `XX: New Chat` and named by its first prompt (`XX: Fix Login Page`); a prompt that comes
  during the wait registers and names it in one step.  A chat it first sees through its very first prompt (OpenCode
  loads a plugin with the first prompt of a fresh server) is registered and named by that prompt in one step.  A chat
  that already has a name keeps its words under the letter.  Only a prompt that names the chat, and then at most one
  every half hour, runs the hook, so a steady-state prompt costs nothing; a chat the Operator has no letter for is
  asked again ten minutes later, and one with a letter and no name (a first prompt of only a link) at its next prompt.
- OpenCode loads the plugin once for each directory it uses, in one process, and tells every copy the events of every
  chat; the copies share one engine on globalThis and drop an event they were told before (the durable sequence number).
- OpenCode names a chat from its first prompt by itself, with a model, about the time the hook answers.  The plugin
  never writes over a name it did not give: it reads the chat's title before it writes, and a name that arrived meanwhile
  is taken in and put under the letter (`AB: Mutex one-sentence explanation`).  A `session.renamed` event is a cue to
  look at the chat's title now, not a title to believe, because the plugin's own titles come back through it, late.

Who takes a letter.  Every OpenCode chat the plugin sees, except the ones that say they take none.  Where the plugin
runs decides what it can see.  `opencode run` and `opencode mini` use the background service (`opencode serve
--service`), one detached process that serves every client; its environment is the environment of whichever client
started it, so AGENT_LAUNCHER, AGENT_LAUNCH_SEAT and `SESSION_LETTER=0` say nothing about the
client of a chat, and the plugin ignores them there (and runs the hook without them, so that one launcher-run client
cannot switch the letters off for every later chat, nor one plain client switch them on for a launcher's).  A private
server (`serve --stdio`, which the client starts as its own child: ACP, which BotFleet uses, and `--standalone`) has
the client's environment, and there those variables apply as they do for any platform: a launcher's session and the
off switches take no letter.  In the shared service the signals are per chat:
- a title that begins with `[no-letter]` (`opencode run --title "[no-letter] pr-sweep" ...`; the sweep's `opencode`
  entry in `scripts/pr_sweep/platforms.json` carries it, because its workers are headless runs and the plugin cannot
  tell a one-shot from a chat in the app: both create the session and send the prompt within milliseconds);
- session metadata `{"platform_letter": "off"}`, which an API client sets when it creates the session;
- a chat that a chat of either kind started (a sweep worker's sub-agents).
The title is read when the chat is registered, a moment after it is created, so a title given with the chat counts.
The hook also refuses a payload whose title carries the mark (the spec's `kind` answers "headless").  A one-shot that
is not marked and ends before the hook has answered (the server's hook makes two ssh hops, about 3 seconds) is still
finished, because the shared service outlives the client and the hook is started detached.

No double registration.  OpenCode with a Claude model is still OpenCode: the process never sets
CLAUDE_CODE_ENTRYPOINT (the string is in neither binary, v2.1.1 on the server and v2.2.2 on the Mac), and the
Claude hook lives in the `hooks` of `~/.claude/settings.json`, which only Claude Code runs: on a scratch OpenCode with
CLAUDE_CODE_ENTRYPOINT=cli in its environment and marker hooks in that file, no marker fired and the registry held no
`claude` row (opencode_letter_plugin/README.md).  So the Claude row's hook never runs for an OpenCode chat, and this
adapter registers under the platform `opencode` and the seat OPENCODE only.

Installing.  `platform-letter install --platform opencode [--location server] [--check | --remove]` puts
the plugin directory in the `plugins` array and touches nothing else of opencode.json (its other keys are never read
into the output).  The plugin is not copied: the entry names the directory inside the host's managed checkout (the
Mac's managed runtime, the server's fleet-cli `current` link), so a merge updates the plugin with the checkout, and
a running OpenCode takes up the new file with its next restart.  A task lane's checkout is refused, because its path goes away.
There is no trust step: OpenCode loads a plugin listed in its config with no approval.  Chats that are already open load the
plugin with their next prompt in a restarted OpenCode.

Python 3.11+, standard library only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import quote

from . import platform_letter as PL

PLATFORM = "opencode"
SEAT = "OPENCODE"
SOURCE = "opencode-letter-plugin"
PLUGIN_DIRNAME = "opencode_letter_plugin"
PACKAGE_DIRNAME = "simple_tools"
# A plugin directory to list instead of the checkout's own (a test).
ENV_PLUGIN_DIR = "OPENCODE_LETTER_PLUGIN_DIR"

# The names OpenCode gives a chat before anything names it.  A chat with one of them is unnamed.
DEFAULT_TITLE = re.compile(r"^(?:New session|Child session)(?: - \d{4}-\d{2}-\d{2}T[\d:.]+Z?)?$")

#: The title a lettered chat carries:  the letter's whole identity ("PP.2.S: ", AFC-974), or an
#: older form of it ("PP: ", "PP.2: "), then the chat's own words.  This is the shape the plugin
#: writes, so a chat whose title does not begin with it holds no letter.  One letter or two, the
#: shape the registry still reads:  a chat that holds a single letter from before the pairs rule
#: keeps it until it registers on its own, and the repair does not move it a pair by force.
LETTERED_TITLE = PL.LETTER_PREFIX

#: How many chats one unlettered pass names, and how old a chat may be to be named by it.  A
#: chat that is weeks old is not this pass's business:  the owner is looking at today's chats.
UNLETTERED_SCAN = 50
UNLETTERED_MAX_AGE_SECONDS = 14 * 24 * 60 * 60
#: How many parents one pass reads beside its candidates, for the rule that a child of a chat
#: which takes no letter takes none either.
UNLETTERED_PARENT_SCAN = 200

#: The store OpenCode keeps its chats in on this host, and the table the live rows are in.
STORE_REL = os.path.join(".local", "share", "opencode", "opencode.db")
#: How long a title write to the runtime may take.
RENAME_TIMEOUT = 20


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


#: A chat whose title begins with this takes no letter (a headless run, a sweep worker).  The plugin has the same string
#: as NO_LETTER_MARK, and the sweep's `opencode` entry in scripts/pr_sweep/platforms.json passes it as the title.
NO_LETTER_MARK = "[no-letter]"


def no_letter(title: object) -> bool:
    return PL.one_line(title).lower().startswith(NO_LETTER_MARK)


def opencode_kind(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
    """A chat the plugin says another chat started is a sub-thread, any other is a chat in its own right, and one that
    carries the no-letter mark in its title is a headless run, which takes none."""
    if no_letter(payload.get("title")):
        return "headless"
    return "subagent" if _text(payload.get("parent_session_id")) else "chat"


def opencode_title(payload: Mapping[str, Any], env: Mapping[str, str] | None = None) -> str:
    """The title OpenCode shows now, "" for a chat nothing has named yet."""
    title = PL.one_line(payload.get("title"))
    return "" if DEFAULT_TITLE.match(title) else title


# --------------------------------------------------------------------------------------------
# The store, and the chats the plugin did not see
# --------------------------------------------------------------------------------------------


def store_path(env: Mapping[str, str]) -> Path:
    """The OpenCode runtime store this host keeps its chats in.

    It is the runtime's own file, read only, and it holds every chat of every project on this
    host:  the plugin inside OpenCode hears a chat's own events and nothing else, so a chat that
    went quiet before the plugin was loaded keeps its own name and takes no letter until
    something reaches it.  This store is what names those chats."""
    explicit = (env.get("OPENCODE_WAKE_STORE") or env.get("OPENCODE_STORE") or "").strip()
    if explicit:
        return Path(explicit)
    home = str(env.get("HOME") or os.path.expanduser("~"))
    return Path(home) / STORE_REL


def _chat_rows(env: Mapping[str, str], since_ms: int, limit: int) -> list[dict[str, Any]] | None:
    """The chats this host has that a repair pass may name, newest first, read only.

    The bounds are in the query and not in Python:  the store grows with every chat on the
    host, and a pass that read the whole table would cost the whole history every hour.  The
    live table is `session_v2`:  `id`, the title the chat shows, the chat that started it, the
    archive stamp and the time it was created.  A store that is not there, or that cannot say
    what it holds, answers None:  a pass that cannot say is no pass."""
    db = store_path(env)
    if not db.is_file():
        return None
    try:
        conn = sqlite3.connect("file:" + quote(str(db)) + "?mode=ro", uri=True, timeout=2.0)
    except (OSError, sqlite3.Error):
        return None
    try:
        rows = conn.execute(
            "SELECT id, title, parent_id, time_archived, time_created FROM session_v2 "
            "WHERE time_created >= ? AND (time_archived IS NULL OR time_archived <= 0) "
            "ORDER BY time_created DESC LIMIT ?",
            (int(since_ms), int(limit)),
        ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    return [
        {
            "id": str(row[0] or ""),
            "title": str(row[1] or ""),
            "parent_id": str(row[2] or ""),
            "archived": row[3],
            "created": row[4],
        }
        for row in rows
        if row and row[0]
    ]


def _chat_row(env: Mapping[str, str], sid: str) -> dict[str, Any] | None:
    """One chat's own row, read only.  None when the store does not hold it.

    A single row, so it costs nothing however many chats the store holds:  the library asks
    about one chat at a time (a chat's own start, and the parent a sub-thread registers
    after), and that chat may be older than any pass's age bound."""
    db = store_path(env)
    if not db.is_file():
        return None
    try:
        conn = sqlite3.connect("file:" + quote(str(db)) + "?mode=ro", uri=True, timeout=2.0)
    except (OSError, sqlite3.Error):
        return None
    try:
        row = conn.execute(
            "SELECT id, title, parent_id, time_archived, time_created FROM session_v2 WHERE id = ?",
            (sid,),
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    if not row or not row[0]:
        return None
    return {
        "id": str(row[0] or ""),
        "title": str(row[1] or ""),
        "parent_id": str(row[2] or ""),
        "archived": row[3],
        "created": row[4],
    }


def _parent_titles(env: Mapping[str, str], parent_ids: list[str]) -> dict[str, str]:
    """The titles of the parents the candidates name, read only.

    A parent may be older than the candidates, or archived, so it is asked for by id rather
    than taken from the candidate list.  The list is bounded by the number of candidates."""
    ids = list(dict.fromkeys(pid for pid in parent_ids if pid))
    if not ids:
        return {}
    db = store_path(env)
    if not db.is_file():
        return {}
    titles: dict[str, str] = {}
    try:
        conn = sqlite3.connect("file:" + quote(str(db)) + "?mode=ro", uri=True, timeout=2.0)
    except (OSError, sqlite3.Error):
        return {}
    try:
        for start in range(0, len(ids), UNLETTERED_PARENT_SCAN):
            chunk = ids[start : start + UNLETTERED_PARENT_SCAN]
            rows = conn.execute(
                "SELECT id, title FROM session_v2 WHERE id IN (%s)" % ",".join("?" * len(chunk)),
                chunk,
            ).fetchall()
            for row in rows:
                if row and row[0]:
                    titles[str(row[0])] = str(row[1] or "")
    except sqlite3.Error:
        return titles
    finally:
        conn.close()
    return titles


def _archived(value: object) -> bool:
    """Whether the archive stamp says this chat is archived.  The stamp is a millisecond time or
    nothing at all, so anything that is not a positive number reads as not archived."""
    try:
        return int(value or 0) > 0
    except (TypeError, ValueError):
        return True


def opencode_unlettered_sessions(env: Mapping[str, str]) -> list[str] | None:
    """This host's OpenCode chats that hold no letter on their title, newest first, for the
    repair a chat's start sets off (`platform_letter.repair_after_start`).

    The plugin hears a chat's own events, so a chat that went quiet before the plugin was
    loaded keeps the name OpenCode gave it and takes no letter until something reaches it:  the
    plugin's own events never come for it.  This is the list of those chats, so the fleet's one
    repair pass can letter them.

    Ids only, bounded by the count and by the age, and any doubt leaves a chat out:  a chat
    marked for no letter takes none, an archived chat is over, a chat that already carries a
    letter is lettered, and a chat whose title is the runtime's own default name is not a chat
    anybody is looking at.  A store that is not there answers None:  no pass this time.

    A chat another chat started is left out when that parent takes no letter.  The plugin
    silences such a chat ("a sweep worker's sub-agents are not chats of anyone's"), so the
    repair must not letter it either:  a parent that takes no letter is never registered, so the
    child would be registered with no parent and would take a doubled main-chat pair, and the
    pool of those is twenty-six pairs for the whole fleet."""
    now = time.time()
    since_ms = int((now - UNLETTERED_MAX_AGE_SECONDS) * 1000)
    rows = _chat_rows(env, since_ms, UNLETTERED_SCAN)
    if rows is None:
        return None
    titles = {row["id"]: row["title"] for row in rows}
    titles.update(_parent_titles(env, [row["parent_id"] for row in rows]))
    found: list[str] = []
    for row in rows:
        if len(found) >= UNLETTERED_SCAN:
            break
        title = PL.one_line(row["title"])
        if not title or DEFAULT_TITLE.match(title):
            continue
        if no_letter(title):
            continue  # a chat marked for no letter takes none
        if LETTERED_TITLE.match(title):
            continue  # it holds a letter already
        if _archived(row["archived"]):
            continue
        parent = row["parent_id"]
        if parent:
            parent_title = titles.get(parent)
            if parent_title is not None and no_letter(parent_title):
                continue  # its parent takes no letter, so this chat is silenced with it
        found.append(row["id"])
    return found


def opencode_chat_payload(sid: str) -> Mapping[str, Any]:
    """A chat's own start event, as the library's question about a chat the plugin did not fire
    for:  the chat's id, the chat that started it, and the name OpenCode shows it under.

    The parent is in the payload, so a chat another chat started registers after that parent and
    takes the pair after the parent's, the way a chat the plugin saw takes it."""
    row = _chat_row(os.environ, sid)
    if row is None:
        return {"event": "start", "session_id": sid, "source": "startup"}
    payload: dict[str, Any] = {
        "event": "start",
        "session_id": sid,
        "source": "startup",
        "title": row["title"],
    }
    if row["parent_id"]:
        payload["parent_session_id"] = row["parent_id"]
    return payload


def _opencode_binary(env: Mapping[str, str]) -> str | None:
    """The `opencode` CLI on this host:  the setting, then PATH, then the runtime's own folder."""
    for candidate in (env.get("OPENCODE_BIN"), shutil.which("opencode", path=env.get("PATH"))):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return os.path.abspath(candidate)
    home = str(env.get("HOME") or os.path.expanduser("~"))
    packaged = os.path.join(home, ".opencode", "bin", "opencode")
    if os.path.isfile(packaged) and os.access(packaged, os.X_OK):
        return packaged
    return None


def opencode_rename(request: PL.TitleRequest) -> bool:
    """Put the title on the chat, through the runtime's own API.

    The plugin writes titles itself (`ctx.session.update`), but the library's repair pass runs
    outside OpenCode, so it needs the runtime's own way in.  `opencode api session.update` is
    that way:  the CLI finds the running service and holds its own credentials, so nothing here
    reads a service password and nothing is written to disk.

    A chat with no descriptive name yet is left alone:  OpenCode names a chat itself, from its
    first message, and a name put on it before the runtime has said anything is one the runtime
    puts its own over."""
    words = str(request.words or "").strip()
    if not request.session_id or not words or words == PL.PLACEHOLDER:
        return False
    env = request.env
    binary = _opencode_binary(env)
    if not binary:
        return False
    body = json.dumps({"title": request.title}, ensure_ascii=False)
    try:
        done = subprocess.run(
            [
                binary,
                "api",
                "session.update",
                "--param",
                "sessionID=" + request.session_id,
                # The body is one attached token, so the child can never read a value that
                # begins with a dash as a flag of its own.
                "--data=" + body,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=RENAME_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


SPEC = PL.PlatformSpec(
    platform=PLATFORM,
    seat=SEAT,
    source=SOURCE,
    display="OpenCode",
    session_id=PL.from_payload("session_id"),
    parent_id=PL.from_payload("parent_session_id"),
    kind=opencode_kind,
    current_title=opencode_title,
    # An archived or deleted chat is over; the plugin sends no other end.
    close_reasons=("archived", "deleted"),
    output="json",
    title_in_output=True,
    title_writer=opencode_rename,
    session_env=("OPENCODE_SESSION_ID",),
    chat_payload=opencode_chat_payload,
    unlettered_sessions=opencode_unlettered_sessions,
)


# --------------------------------------------------------------------------------------------
# Installing the plugin
# --------------------------------------------------------------------------------------------


class PluginDirError(ValueError):
    pass


def config_file(env: Mapping[str, str], home: str) -> str:
    """OpenCode's config file: under XDG_CONFIG_HOME when that is set (OpenCode follows it), else ~/.config."""
    base = _text(env.get("XDG_CONFIG_HOME")) or os.path.join(home, ".config")
    return os.path.join(base, "opencode", "opencode.json")


def plugin_dir(env: Mapping[str, str], home: str, source: str = "") -> str:
    """The directory the config entry names: a stable path to this checkout's plugin, never a lane's.  `source` is
    the plugin directory of the checkout the code runs from (a test names another)."""
    forced = _text(env.get(ENV_PLUGIN_DIR))
    if forced:
        if not os.path.isabs(forced) or not os.path.isfile(os.path.join(forced, "index.js")):
            raise PluginDirError(
                "%s must be an absolute directory that holds index.js" % ENV_PLUGIN_DIR
            )
        return forced
    real = source or os.path.join(os.path.dirname(os.path.realpath(__file__)), PLUGIN_DIRNAME)
    if not os.path.isfile(os.path.join(real, "index.js")):
        raise PluginDirError("this checkout has no %s/index.js" % PLUGIN_DIRNAME)
    # The server's runtime is the fleet-cli checkout, reached through its `current` link so a release that moves the
    # link moves the plugin with it.
    current = os.path.join(home, ".local", "share", "fleet-cli", "current")
    root = os.path.realpath(current)
    resolved = os.path.realpath(real)  # a link in the path (macOS /var) must not hide the match
    if os.path.isdir(root) and (resolved == root or resolved.startswith(root + os.sep)):
        return os.path.join(current, os.path.relpath(resolved, root))
    parts = real.split(os.sep)
    if "lanes" in parts:
        after = parts[parts.index("lanes") + 1 : parts.index("lanes") + 2]
        if after != ["_managed"]:
            raise PluginDirError(
                "this is a task lane's checkout, which goes away; run the installer from the host's managed "
                "runtime (~/.local/bin/platform-letter)"
            )
    return real


def entry_path(entry: object) -> str:
    """The plugin path in a `plugins` entry (a string, `{"package": path, "options": {...}}`, or `[path, options]`)."""
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict) and isinstance(entry.get("package"), str):
        return entry["package"]
    if isinstance(entry, list) and entry and isinstance(entry[0], str):
        return entry[0]
    return ""


def entry_options(entry: object) -> dict[str, Any]:
    if isinstance(entry, dict) and isinstance(entry.get("options"), dict):
        return entry["options"]
    if isinstance(entry, list) and len(entry) > 1 and isinstance(entry[1], dict):
        return entry[1]
    return {}


def is_ours(entry: object) -> bool:
    """The entry lists a directory named like this plugin's, whichever host, release or home wrote it: a plugin that
    merely has a similar name elsewhere is not ours (it needs `simple_tools` as its parent)."""
    parts = [p for p in entry_path(entry).replace("\\", "/").split("/") if p not in ("", ".")]
    return len(parts) >= 2 and parts[-1] == PLUGIN_DIRNAME and parts[-2] == PACKAGE_DIRNAME


def make_entry(directory: str, where: str, kept: Mapping[str, Any] | None = None) -> Any:
    """A bare path where the plugin needs to be told nothing (the Mac), else the object form with the options.  `kept`
    are the options of the entry being replaced: every key of them stays (the plugin's `log` and `command` are set by
    hand, and a refresh must not drop them) except `remote`, the ssh hop that no longer exists, and `where` replaces
    only the location."""
    options: dict[str, Any] = dict(kept or {})
    options.pop("remote", None)
    if where:
        options["location"] = where
    return {"package": directory, "options": options} if options else directory


class ShapeError(ValueError):
    pass


def merge(doc: dict[str, Any], entry: Any | None) -> tuple[dict[str, Any], str]:
    """(the new document, what was done): the `plugins` array holds our entry exactly once (`entry` None takes it
    out).  Every other key and every other entry stays as it is, in its place."""
    new = json.loads(json.dumps(doc))
    plugins = new.get("plugins")
    if plugins is None:
        plugins = []
    elif not isinstance(plugins, list):
        raise ShapeError("'plugins' in opencode.json is not a list")
    ours = [i for i, e in enumerate(plugins) if is_ours(e)]
    if entry is None:
        if not ours:
            return new, "unchanged"
        kept = [e for i, e in enumerate(plugins) if i not in ours]
        if kept:
            new["plugins"] = kept
        else:
            new.pop("plugins", None)  # the array was only ours
        return new, "removed"
    if len(ours) == 1 and plugins[ours[0]] == entry:
        return new, "unchanged"
    if not ours:
        plugins.append(entry)
        new["plugins"] = plugins
        return new, "added"
    plugins[ours[0]] = entry
    for i in reversed(ours[1:]):
        del plugins[i]
    new["plugins"] = plugins
    return new, "updated"


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key %r" % key)
        out[key] = value
    return out


def _indent(text: str) -> str | int:
    match = re.search(r'^([ \t]+)"', text, re.MULTILINE)
    if not match:
        return 2
    return "\t" if match.group(1).startswith("\t") else len(match.group(1))


def install(options: PL.InstallOptions, env: Mapping[str, str], stdout: TextIO) -> int:
    """`install --platform opencode [--location server|mac] [--check | --remove]`.

    It is idempotent: a current entry is left alone, an outdated one is replaced where it stands, a missing one is
    appended, and running it again without --location keeps the one installed, and every option set by
    hand (`log`, `command`, `shared`, `settle`) stays too, so a refresh and `--check` agree.  The file it rewrites is
    backed up first (`<file>.bak-letter-<UTC stamp>`, 0600), keeps its mode and its indent, and is replaced whole or
    not at all.  A file that is not a JSON object, has a duplicate key, or whose `plugins` is not a list is refused
    untouched.  Only the entry is described in the answer: no other key of opencode.json is ever printed."""
    home = _text(env.get("HOME")) or os.path.expanduser("~")
    path = config_file(env, home)
    if options.location and options.location not in PL.LOCATIONS:
        return PL._emit(stdout, {"error": "--location must be mac or server"}, 2)
    if not os.path.isdir(os.path.dirname(path)):
        missing = os.path.dirname(path)
        return PL._emit(
            stdout, {"error": "OpenCode has no config directory here (%s)" % missing}, 2
        )
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        doc = json.loads(text, object_pairs_hook=_no_duplicates)
        existed = True
    except FileNotFoundError:
        text, doc, existed = "", {}, False
    except ValueError as exc:
        return PL._emit(stdout, {"error": "%s is not valid JSON (%s)" % (path, str(exc)[:80])}, 2)
    if not isinstance(doc, dict):
        return PL._emit(stdout, {"error": "%s is not a JSON object" % path}, 2)
    plugins = doc.get("plugins")
    if plugins is not None and not isinstance(plugins, list):
        return PL._emit(stdout, {"error": "'plugins' in %s is not a list" % path}, 2)
    have = [e for e in plugins or [] if is_ours(e)]
    installed = next(iter(have), None)
    inherited = entry_options(installed)
    where = options.location or _text(inherited.get("location"))
    try:
        directory = plugin_dir(env, home)
    except PluginDirError as exc:
        if options.remove:
            directory = entry_path(installed) if installed is not None else ""
        else:
            return PL._emit(stdout, {"error": str(exc)}, 2)
    want = make_entry(directory, where, inherited) if directory else None
    hook = os.path.join(home, ".local", "bin", PL.ENTRY)
    if options.check:
        answer = {
            "platform": PLATFORM,
            "path": path,
            "installed": {"plugins": bool(have)},
            "current": {"plugins": len(have) == 1 and have[0] == want},
            "hook_present": os.path.exists(hook),
        }
        ok = answer["installed"]["plugins"] and answer["current"]["plugins"]
        return PL._emit(stdout, answer, 0 if ok else 1)
    try:
        new, action = merge(doc, None if options.remove else want)
    except ShapeError as exc:
        return PL._emit(stdout, {"error": str(exc)}, 2)
    if action == "unchanged":
        return PL._emit(stdout, {"platform": PLATFORM, "changed": [], "path": path}, 0)
    backup = ""
    if existed:
        mode = os.stat(path).st_mode & 0o777
        backup = PL._backup(path)
    else:
        mode = 0o600
    body = (json.dumps(new, indent=_indent(text), ensure_ascii=False) + "\n").encode("utf-8")
    tmp = path + ".letter.tmp"
    PL._write_private(tmp, body, mode)
    os.replace(tmp, path)
    answer: dict[str, Any] = {
        "platform": PLATFORM,
        "changed": ["plugins"],
        "action": action,
        "path": path,
        "backup": backup,
    }
    if not options.remove:
        answer["plugin"] = directory
        notes = []
        if not os.path.exists(hook):
            notes.append("%s does not exist yet; the plugin takes no letter until it does" % hook)
        if sys.platform != "darwin" and not where:
            notes.append("this host is not the Mac: install with --location server")
        if notes:
            answer["notes"] = notes
    return PL._emit(stdout, answer, 0)
