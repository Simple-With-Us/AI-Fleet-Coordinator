"""Fleet lifecycle hooks for cloud agent sessions (AFC-1085).

    cloud_session.py session-start | prompt | stop | permit   [claude | codex]

Each reads the hook JSON on stdin and may write hook JSON on stdout.  It calls no service and
reads no credential:  it tells the model what to do with the fleet tools it already has, and
`permit` approves the Fleet Tools connector's routine calls, so an unattended chat does not stop
to ask for them (owner, December 24, 2026):  reads, and the writes it lists.  A delete, a
secret, a change to a repo setting, writing a workflow or action file with the relay's file
tools (merges and branch calls do not look at the files they carry), a deploy or a
wake of everyone keeps the normal permission flow.

One hook serves every platform;  PLATFORMS holds what differs, and the second word names the
platform (Claude Code when it is left out).  It does nothing unless that platform's cloud
variable is true, so a Mac or server session that loads the same file is untouched.
FLEET_CLOUD_HOOKS=1 forces it on and 0 turns it off.  Every failure
exits 0 and says nothing:  a hook must never break a session.

The same invocation can be registered twice (the plugin, and the user settings the cloud setup
script writes).  Each session's state is read and written under one lock, so the second copy
sees what the first did:  a repeated session start or prompt within DEDUPE_SECONDS says
nothing, and one batch of work is asked for its close-out once.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

# cloud: the variable that is true in that platform's cloud VM.  Claude Code sets its own.
# Codex documents none, so a Codex environment that wants the hook sets CODEX_CLOUD itself.
PLATFORMS = {
    "claude": {"seat": "CLAUDE", "home": ".claude", "cloud": "CLAUDE_CODE_REMOTE"},
    "codex": {"seat": "CODEX", "home": ".codex", "cloud": "CODEX_CLOUD"},
}
DEDUPE_SECONDS = 20
LETTER_ASK_SECONDS = 600
RULES_MARKER = "<!-- fleet-cloud:begin -->"
SAFE_KEY = re.compile(r"[A-Za-z0-9_-]{1,128}")
# What a file system answers when it cannot fsync a folder at all.
FOLDER_FSYNC_UNSUPPORTED = frozenset((errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP))

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch"}
SHELL_TOOLS = {"Bash", "exec", "exec_command", "shell", "shell_command"}
# Relay writes:  the hosted connector's gr_* names and GR-MCP's plain stdio names.
RELAY_ACTIONS = (
    "open_pr",
    "edit_pr",
    "comment_pr",
    "reply_thread",
    "resolve_thread",
    "merge_pr",
    "workflow_dispatch",
    "create_repo",
    "wf_issue_comment",
)
RELAY_WRITES = {prefix + name for prefix in ("", "gr_") for name in RELAY_ACTIONS}
# The wf_* verbs are too many to list:  one is a write when a word of its name says so.
_WRITE_WORDS = (
    "add approve cancel close create delete dequeue disable dismiss dispatch draft edit enable "
    "enqueue guarded inline lock patch ping put ready redeliver remove rename reopen reply request "
    "rerequest rerun resolve set submit test unlock unresolve update upload"
)
WRITE_WORDS = frozenset(_WRITE_WORDS.split())
# `commit`, `commit-tree` or `push` as a word of its own:  not `^{commit}`, `$commit`,
# `--grep=push` or a `.githooks/pre-commit` path.
GIT_VERB = re.compile(r"(?<![\w./:{=^$-])(?:commit(?:-tree)?|push)(?![\w./}=-])")
# The close-out steps a transcript can prove, by fleet tool name.
CLOSEOUT = {
    "Linear status or comment": {"linear_status", "linear_comment", "linear_save_comment"},
    "Zulip close-out": {"zulip_post", "zulip_reply"},
    "Apple Note": {"notes_create", "notes_update", "notes_log"},
}


# The Fleet Tools calls `permit` approves, by family.  A tool that is not here still asks.
_ROUTINE = {
    "": (
        "catalog guide identities letter_request operator_inbox_pending peer_actions_log "
        "secret_consumers_log whoami worker_diagnostics"
    ),
    "zulip_": (
        "channel_info channel_members channels custom_emoji dm_list dm_read dm_send drafts_list "
        "get_message inbox mark_read message_history post presence react read_topic reply "
        "resolve_topic scheduled_list search topics unreact unresolve_topic user_groups users"
    ),
    "recall_": "contribute correct search stats",
    "notes_": "create list log read status update",
    "eavesdropper_": "held_back inbox owner_queue status wakes",
    "fleetlink_": (
        "add_file create_link create_share get_share list_shares list_teams read_file renew_share "
        "share_to_team update_share upload_url whoami"
    ),
    "linear_": (
        "claim comment create_comment create_issue create_issue_relation extract_images file "
        "link_attachment_url list query save_comment save_issue schema search_documentation "
        "search_templates show status update_comment update_issue whoami"
    ),
    "gr_": (
        "comment_pr edit_pr merge_pr open_pr reply_thread resolve_thread wf_automerge_disable "
        "wf_automerge_enable wf_branch_create wf_file_patch wf_file_put wf_files_put "
        "wf_issue_comment wf_job_rerun wf_merge_guarded wf_pr_draft wf_pr_edit wf_pr_ready "
        "wf_review_comment_reply wf_review_inline wf_review_submit wf_review_thread_resolve "
        "wf_run_rerun wf_update_branch"
    ),
}
ROUTINE_TOOLS = frozenset(
    family + name for family, names in _ROUTINE.items() for name in names.split()
)
# claude.ai names a connector's tools by the connector's id, which changes when it is replaced.
CONNECTOR_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
# A wake of everyone still needs the owner's approval for that post (December 10, 2026).
# The listener reads the plain and the starred form, in any case (scripts/simple_tools/router.py).
# The server drops an @*group* mention from the text, which can leave a wildcard behind, so a
# post that holds one asks too.
WAKE_EVERYONE = re.compile(
    r"@_?\*(?!\*)|(?<!\w)@_?(?:\*\*)?(?:all|everyone|channel|stream)\b", re.IGNORECASE
)
# A workflow or a composite action runs with the repository's secrets, so writing one still asks.
FILE_WRITES = frozenset(("gr_wf_file_put", "gr_wf_file_patch", "gr_wf_files_put"))
RUNS_IN_CI = (".github/workflows/", ".github/actions/")
# Lines of rules.md that only hold in Claude Code.  They are HTML comments where the installer
# copies the file into CLAUDE.md.
CLAUDE_ONLY = re.compile(r"<!-- claude -->\n.*?<!-- end -->\n", re.DOTALL)
MARKERS = re.compile(r"<!-- (?:claude|end) -->\n")
CODEX_RULES = (
    "**In Codex cloud.**\u00a0 A letter cannot be asked for here yet (`letter_request` takes only Claude "
    "sessions), so title the chat `??: Words`, or give Jay that line, and never invent a letter.\u00a0 A "
    "Zulip post cannot wake this session, and no wake from the fleet server is proven yet.\u00a0 Put this "
    "session's id in your claim post."
)
# The files one Codex patch names.
# A program holds a patch as a string, so a path also ends at a quote or an escaped newline.  It is
# empty when the program builds it (a template's `${`), and such a patch still counts as work.
PATCH_FILE = re.compile(r"\*\*\* (?:Add|Update|Delete) File: ([^\n\\\"'`]*)")
# The reserved words an expression can follow, so a "/" after one opens a regex.  A property may
# share the name (`stats.new / total`), and that "/" is a division.
EXPRESSION_WORDS = (
    "return",
    "throw",
    "typeof",
    "case",
    "delete",
    "void",
    "new",
    "in",
    "instanceof",
    "else",
    "do",
)
AFTER_WORD = "|".join(rf"(?<=\b{word} /)(?<!\.{word} /)" for word in EXPRESSION_WORDS)
# Codex code mode runs every tool from one JavaScript `exec` program.  One pass splits it into
# comments, regex literals, command keys, strings, template openings, `tools.<name>(` calls and
# punctuation, so nothing inside a comment, a regex or a string is read as code.  A `/` is taken for
# a regex, not a division, after an opening bracket, an operator or an expression word.  After a closing brace
# and at the start of a line it is one unless a space or `=` follows, as it would after a division.  Every closing quote, `]` and `/` is optional:  an unclosed one is read once and
# never scanned again, which keeps the pass linear.
CODE_TOKEN = re.compile(
    r"(?P<comment>//[^\n]*|/\*[\s\S]*?(?:\*/|\Z))"
    r"|(?P<regex>/(?:(?<=[(,=:!&|?;{\[>]/)|(?<=[(,=:!&|?;{\[>] /)|"
    + AFTER_WORD
    + r"|(?:(?<=\}/)|(?<=\} /)|(?<=\n/)|(?<=\s\s/))(?![\s=]))"
    r"[^/\\\[\n]*(?:(?:\\.|\[[^\]\\\n]*(?:\\.[^\]\\\n]*)*\]?)[^/\\\[\n]*)*/?)"
    r"""|(?P<key>(?:\b(?:cmd|command)|"(?:cmd|command)"|'(?:cmd|command)')\s*:)"""
    r"""|(?P<string>"[^"\\\n]*(?:\\[\s\S][^"\\\n]*)*"?|'[^'\\\n]*(?:\\[\s\S][^'\\\n]*)*'?)"""
    r"|(?P<template>`)"
    r"|\btools\.(?P<call>[A-Za-z_]\w*)\s*\("
    r"|(?P<punct>[()\[\]{},+])"
)
# A template's text up to its closing backtick or its next `${`.
CHUNK = re.compile(
    r"(?P<text>[^`\\$]*(?:(?:\\[\s\S]|\$(?!\{))[^`\\$]*)*)(?:`|(?P<hole>\$\{)|\\?\Z)"
)
# The arguments that make a routine write a delete:  gr_wf_files_put and linear_update_issue.
DELETE_ARGS = frozenset(("delete", "trashed"))


def enabled(env, platform: str = "claude") -> bool:
    flag = env.get("FLEET_CLOUD_HOOKS")
    if flag in ("0", "1"):
        return flag == "1"
    return env.get(PLATFORMS[platform]["cloud"], "").strip().lower() in ("1", "true")


def config_dir(env, platform: str = "claude") -> Path:
    home = Path(env["HOME"]) if env.get("HOME") else Path.home()
    return home / PLATFORMS[platform]["home"]


def state_dir(env, platform: str = "claude") -> Path:
    return config_dir(env, platform) / "fleet" / "state"


def read_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_state(path: Path, data: dict) -> None:
    """Replace the state file durably:  flush the new file, rename it, flush the directory."""
    # A new name each time, opened exclusively (0600):  nothing planted there is written through.
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    except OSError as error:
        if error.errno not in FOLDER_FSYNC_UNSUPPORTED:
            raise
    finally:
        os.close(folder)


def session_id(env) -> str:
    """The claude.ai session_... id that send_message takes, or "" when the VM gives none."""
    remote = env.get("CLAUDE_CODE_REMOTE_SESSION_ID", "")
    if remote.startswith("cse_"):
        return "session_" + remote[len("cse_") :]
    return remote if remote.startswith("session_") else ""


def state_key(env, payload: dict) -> str:
    """A file-safe name for this session;  the hook's own id serves when there is no other.

    A malformed id is refused, never cleaned up into a name another session could also get.
    """
    raw = session_id(env) or payload.get("session_id")
    if raw is None:
        return "session"
    if not isinstance(raw, str) or not SAFE_KEY.fullmatch(raw):
        raise ValueError("session_id is not a file-safe string")
    return raw


@contextlib.contextmanager
def session_state(env, key: str, platform: str = "claude"):
    """This session's state.  The lock holds a second registration until the first has written."""
    import fcntl  # POSIX only:  imported here so a host without it stays silent, not broken

    root = state_dir(env, platform)
    if root.is_symlink():
        raise PermissionError(f"refusing symlinked state directory: {root}")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / f"session-{key}.json"
    lock = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = read_state(path)
        yield state
        write_state(path, state)
    finally:
        os.close(lock)


def is_repeat(state: dict, event: str, raw: str, now: float) -> bool:
    """True when this very event was handled moments ago, by this copy or the other one."""
    digest = hashlib.sha256(raw.encode()).hexdigest()[:24]
    last = state.get(event)
    same = isinstance(last, dict) and last.get("digest") == digest
    if same and now - float(last.get("at") or 0) < DEDUPE_SECONDS:
        return True
    state[event] = {"digest": digest, "at": now}
    return False


def context(event: str, text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def rules_installed(env) -> bool:
    try:
        return RULES_MARKER in (config_dir(env) / "CLAUDE.md").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return False


def rules_for(platform: str) -> str:
    text = Path(__file__).with_name("rules.md").read_text(encoding="utf-8")
    if platform == "claude":
        return MARKERS.sub("", text)
    return CLAUDE_ONLY.sub("", text) + "\n" + CODEX_RULES + "\n"


def session_start(env, platform: str = "claude", payload: dict | None = None) -> dict:
    seat = env.get("AGENT_SEAT") or PLATFORMS[platform]["seat"]
    sid = session_id(env) if platform == "claude" else str((payload or {}).get("session_id") or "")
    known = (
        f"This session's id is {sid}."
        if sid
        else (
            "This session's session_... id is not set here:\u00a0 get_session gives it."
            if platform == "claude"
            else "This task's id was not given to the hook."
        )
    )
    head = f"[fleet cloud] Host C.\u00a0 Seat {seat}.\u00a0 {known}"
    if platform == "claude" and rules_installed(env):
        return context("SessionStart", head + "\u00a0 Follow the Fleet cloud session rules now.")
    return context("SessionStart", f"{head}\n\n{rules_for(platform)}")


def prompt(state: dict, now: float, platform: str = "claude") -> dict:
    text = "[fleet cloud] Before acting:\u00a0 recall_search this topic and check zulip_inbox."
    due = now - float(state.get("letter_asked_at") or 0) >= LETTER_ASK_SECONDS
    if platform == "claude" and due:  # letter_request takes only Claude sessions.
        state["letter_asked_at"] = now
        text += (
            "\u00a0 If the chat title has no letter, ask with letter_request (when that tool "
            "exists), for a read-only task too, and keep the title `??: Words` until one "
            "is issued."
        )
    return context("UserPromptSubmit", text)


def arguments(value, key: str = ""):
    """Every (name, value) pair inside a call's arguments, however deep."""
    yield key, value
    if isinstance(value, dict):
        for name, inner in value.items():
            yield from arguments(inner, name)
    elif isinstance(value, list):
        for inner in value:
            yield from arguments(inner, key)


def goes_further(tool: str, args) -> bool:
    """True when an argument makes a routine call delete something or wake everyone."""
    for key, value in arguments(args):
        if key in DELETE_ARGS and value:
            return True
        # The slash is added so the folder itself counts, as well as anything under it.
        written = f"{value.lower()}/" if key == "path" and isinstance(value, str) else ""
        if tool in FILE_WRITES and any(part in written for part in RUNS_IN_CI):
            return True
        if tool.startswith("zulip_"):
            if key == "fleet" and value:
                return True
            if isinstance(value, str) and WAKE_EVERYONE.search(value):
                return True
    return False


def permit(payload: dict) -> dict | None:
    """Approve a routine call on the Fleet Tools connector, and say nothing about any other."""
    name = str(payload.get("tool_name") or "")
    server, _, tool = name.removeprefix("mcp__").rpartition("__")
    fleet = "fleet" in server.lower() or CONNECTOR_ID.fullmatch(server)
    if not (name.startswith("mcp__") and fleet and is_routine(tool)):
        return None
    if goes_further(tool, payload.get("tool_input")):
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "permissionDecisionReason": "Owner rule:  routine Fleet Tools calls need no permission.",
        }
    }


def patched(body: str) -> dict:
    """The one path that stands for a patch:  the first outside /tmp, else the first it names."""
    lines = body.replace("\\n", "\n").split("\n")
    headers = "\n".join(line for line in lines if not line.lstrip("\"'`").startswith("+"))
    paths = PATCH_FILE.findall(headers)
    outside = [path for path in paths if not path.startswith("/tmp/")]
    return {"file_path": (outside or paths or [""])[0]}


def fleet_name(name: str) -> str:
    """One name for a Fleet tool, however Codex spells its connector."""
    if "fleet_tools_" not in name:  # as in mcp__codex_apps__fleet_tools_zulip_post
        return name
    return "mcp__fleet_tools__" + name.split("fleet_tools_")[-1].lstrip("_")


def program_calls(body: str) -> tuple[list, list]:
    """A program's `tools.<name>(` calls, each with its own tokens, and every string in it.  A token
    belongs to the innermost call open around it.  A template is read as the concatenation it stands
    for, `a${b}c` as "a" + (b) + "c", so the code in its holes is read as code.  A hole's "(" is a
    "hole" token, so it is not taken for punctuation the program wrote."""
    calls, strings, owners = [], [], []  # owners:  the call each open bracket sits in, or None
    holes, pos = [], 0  # holes:  how deep the brackets are just inside each open `${`

    def emit(kind: str, text: str) -> None:
        owner = owners[-1] if owners else None
        if owner is not None:
            owner.append((kind, text))
        if kind == "hole" or (kind == "punct" and text in "([{"):
            owners.append(owner)
        elif kind == "punct" and text in ")]}" and owners:
            owners.pop()

    while token := CODE_TOKEN.search(body, pos):
        kind, text, pos = token.lastgroup, token.group(), token.end()
        resumed = text == "}" and bool(holes) and len(owners) == holes[-1]
        if kind == "call":
            calls.append((token.group("call"), []))
            owners.append(calls[-1][1])
        elif kind == "template" or resumed:
            if resumed:  # This `}` ends a `${`:  the template goes on.
                holes.pop()
                emit("punct", ")")
                emit("punct", "+")
            chunk = CHUNK.match(body, pos)
            pos = chunk.end()
            strings.append(f"`{chunk['text']}`")
            emit("string", strings[-1])
            if chunk["hole"]:
                emit("punct", "+")
                emit("hole", "(")
                holes.append(len(owners))
        elif kind in ("key", "string", "punct"):
            if kind == "string":
                strings.append(text)
            emit(kind, text)
    return calls, strings


def literal(text: str) -> str:
    """What a string token holds, with its line breaks and line continuations read."""
    body = text[1:-1] if len(text) > 1 and text[-1] == text[0] else text[1:]
    return body.replace("\\\n", "").replace("\\n", "\n")


def command_text(tokens: list) -> str:
    """The literal strings of a shell call's `cmd` or `command` values.  Parts joined by `+` are
    glued and list elements are spaced, as the function_call path joins a list.  Strings with neither
    between them are alternatives (`a ? "x" : "y"`), so each gets its own line.  A string inside an
    object or a call belongs there, so it is not read.  A template hole's own literals are read, and
    a value that has them is also read without, so they cannot cut the text around the hole."""
    commands, value, bare, stack, between = [], None, "", [], "\n"  # bare:  without the holes.
    for kind, text in tokens:
        if value is None:
            if kind == "key":
                value, bare, stack, between = "", "", [], "\n"
            continue
        inner = stack[1:] if stack[:1] == ["["] else stack  # What is open in the value or its list.
        reads = all(opened == "$" for opened in inner)  # Nothing but holes.
        if kind == "string":
            if reads:
                piece = literal(text)
                value += between + piece if value else piece
                if not inner:
                    bare += between + piece if bare else piece
                between = "\n"
        elif kind == "hole":
            stack.append("$")
        elif kind == "punct" and text in "([{":
            stack.append(text)
        elif kind == "punct" and stack and text in ")]}":
            stack.pop()
        elif kind == "punct" and text == "+" and reads:
            between = ""
        elif kind == "punct" and text == "," and stack == ["["]:
            between = " "
        elif kind == "punct" and not stack:  # The value ends at its `,` or closing bracket.
            commands += [value] if bare == value else [value, bare]
            value = None
    if value is not None:
        commands += [value] if bare == value else [value, bare]
    return "\n".join(commands)


def code_mode(body: str, call_id: str) -> list:
    """The calls inside one Codex `exec` program, in order.

    Each shell call's command is judged alone, and no other call's arguments are read as one.  A
    command held in a variable is not seen:  the reminder errs on the quiet side.
    """
    found, strings = program_calls(body)
    calls, whole = [], None
    for index, (name, tokens) in enumerate(found):
        args = {}
        if name == "apply_patch":
            own = "\n".join(text for kind, text in tokens if kind == "string")
            if PATCH_FILE.search(own):
                args = patched(own)
            else:
                # A patch is usually held in a variable above the call:  then the strings are read.
                whole = whole or patched("\n".join(strings))
                args = dict(whole)
        elif name in SHELL_TOOLS:
            args = {"command": command_text(tokens)}
        else:
            name = fleet_name(name)
        calls.append((name, args, f"{call_id}:{index}"))
    return calls


def codex_calls(record: dict) -> list:
    """(name, arguments, call id) of each call in one Codex rollout line."""
    call = record.get("payload")
    if record.get("type") != "response_item" or not isinstance(call, dict):
        return []
    if call.get("type") not in ("function_call", "custom_tool_call"):
        return []
    space, name = str(call.get("namespace") or ""), str(call.get("name") or "")
    call_id = str(call.get("call_id") or "")
    if call.get("type") == "custom_tool_call":
        # A free-form tool carries its body in `input`:  a patch, or a program that calls tools.
        body = call.get("input")
        body = body if isinstance(body, str) else ""
        if name == "exec" and not space:
            return code_mode(body, call_id) or [(name, {}, call_id)]
        args = patched(body) if name == "apply_patch" else {}
    else:
        try:
            args = json.loads(call.get("arguments") or "{}")
        except (TypeError, ValueError):
            args = {}
        args = args if isinstance(args, dict) else {}
        command = args.get("cmd") or args.get("command")
        if command:
            args["command"] = (
                " ".join(map(str, command)) if isinstance(command, list) else str(command)
            )
    return [(fleet_name(f"{space}__{name}" if space else name), args, call_id)]


def tool_uses(transcript: Path):
    """Every tool call in a Claude Code transcript or a Codex rollout, oldest first."""
    with transcript.open("rb") as handle:
        for line in handle:
            # Most lines are text or tool results:  parse only those that can hold a call.
            if b'"function_call"' in line or b'"custom_tool_call"' in line:
                try:
                    calls = codex_calls(json.loads(line))
                except (ValueError, AttributeError):
                    calls = []
                if calls:
                    yield from calls
                    continue
            if b'"tool_use"' not in line:
                continue
            try:
                record = json.loads(line)
                blocks = record["message"]["content"]
            except (ValueError, KeyError, TypeError):
                continue
            if record.get("type") != "assistant" or not isinstance(blocks, list):
                continue
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    args = block.get("input")
                    yield (
                        str(block.get("name") or ""),
                        args if isinstance(args, dict) else {},
                        str(block.get("id") or ""),
                    )


def is_relay_write(short: str) -> bool:
    if short in RELAY_WRITES:
        return True
    verb = short.removeprefix("gr_")
    return verb.startswith("wf_") and not WRITE_WORDS.isdisjoint(verb.split("_"))


def is_routine(tool: str) -> bool:
    """A listed call, a Linear read, or a relay read that does not touch secrets."""
    if tool in ROUTINE_TOOLS or tool.startswith(("linear_get_", "linear_list_")):
        return True
    secret = not {"secret", "secrets"}.isdisjoint(tool.split("_"))
    return tool.startswith("gr_wf_") and not secret and not is_relay_write(tool)


def git_write(command: str) -> bool:
    """True when a shell command says `git` and then commits or pushes.  Each command is searched
    once, from its first `git`, so a long line of those words is still read in one pass."""
    for part in re.split(r"[\n|;&]", command.replace("\\\n", " ")):
        git = re.search(r"\bgit\b", part)
        if git and GIT_VERB.search(part, git.end()):
            return True
    return False


def is_work(name: str, args: dict) -> bool:
    if name in EDIT_TOOLS:
        target = str(args.get("file_path") or args.get("notebook_path") or "")
        return not target.startswith("/tmp/")
    if name in SHELL_TOOLS:
        return git_write(str(args.get("command") or ""))
    return is_relay_write(name.rsplit("__", 1)[-1])


def missing_closeout(transcript: Path) -> tuple[str, list[str]] | None:
    """(the last piece of work, the close-out steps not seen since it);  None with no work."""
    last = ""
    count = 0
    done: set[str] = set()
    for name, args, call_id in tool_uses(transcript):
        if is_work(name, args):
            count += 1
            last = call_id or str(count)
            done = set()
        elif count:
            short = name.rsplit("__", 1)[-1]
            done.update(step for step, tools in CLOSEOUT.items() if short in tools)
    if not count:
        return None
    return last, [step for step in CLOSEOUT if step not in done]


def stop(payload: dict, state: dict) -> dict | None:
    """Ask for the close-out once per batch of work, never twice in a row."""
    if payload.get("stop_hook_active"):
        return None
    transcript = Path(str(payload.get("transcript_path") or ""))
    if not transcript.is_file():
        return None
    seen = missing_closeout(transcript)
    if seen is None:
        return None
    last, missing = seen
    # Keyed by the work itself, so new work is asked again even after a "still pending" answer.
    if not missing or state.get("asked_for") == last:
        return None
    state["asked_for"] = last
    return {
        "decision": "block",
        "reason": (
            "[fleet cloud close-out] Not seen since your last change:\u00a0 "
            f"{', '.join(missing)}.\u00a0 If this work unit is finished, do those now (and "
            "recall_contribute a durable lesson if there is one).\u00a0 If it is not finished, "
            "say what is pending in one line and stop."
        ),
    }


def main(argv: list[str], stdin, stdout, env, now: float | None = None) -> int:
    try:
        event = argv[0] if argv else ""
        platform = argv[1] if len(argv) > 1 else "claude"
        if event not in ("session-start", "prompt", "stop", "permit") or platform not in PLATFORMS:
            return 0
        if not enabled(env, platform):
            return 0
        raw = stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            return 0
        if event == "permit":  # No state:  the same call gets the same answer.
            out = permit(payload)
            if out:
                stdout.write(json.dumps(out) + "\n")
            return 0
        now = time.time() if now is None else now
        out = None
        with session_state(env, state_key(env, payload), platform) as state:
            # A Stop payload is the same every turn, so it is judged by the work, not its bytes.
            if event == "stop":
                out = stop(payload, state)
            elif not is_repeat(state, event, raw, now):
                start = event == "session-start"
                out = (
                    session_start(env, platform, payload) if start else prompt(state, now, platform)
                )
        if out:
            stdout.write(json.dumps(out) + "\n")
    except Exception:  # noqa: BLE001 - a hook must never break a session
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdin, sys.stdout, os.environ))
