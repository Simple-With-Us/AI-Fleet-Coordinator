#!/usr/bin/python3
"""Native Codex PreToolUse guardrail for this server's integration trees.

No commands are executed or transcripts read.  This is a conservative tool
guardrail, not an operating-system sandbox.  Opaque shell code that can touch
an integration tree is refused; run task code from a lane instead.

The integration and lane roots are host configuration: set FLEET_CODE_ROOT
and FLEET_LANES_ROOT (or FLEET_APPS_ROOT) in the hook environment, or the
defaults ~/Code and ~/apps/lanes are used, each resolved through symlinks.
"""
import json
import os
from pathlib import Path
import re
import shlex
import sys

BASE = Path(__file__).resolve().parent

try:
    sys.path.insert(0, str(BASE / "vendor"))
    from fleet_lanes import guard as temp_guard
except ImportError:  # versioned tree: fall back to the repository package
    try:
        sys.path.insert(0, str(BASE.parent))
        from fleet_lanes import guard as temp_guard
    except ImportError:
        temp_guard = None


def _root(env_key, fallback):
    value = os.environ.get(env_key) or fallback
    return Path(os.path.realpath(os.path.expanduser(value)))


def _lanes_root():
    if os.environ.get("FLEET_LANES_ROOT"):
        return _root("FLEET_LANES_ROOT", None)
    apps = _root("FLEET_APPS_ROOT", str(Path.home() / "apps"))
    return apps / "lanes"


CODE = _root("FLEET_CODE_ROOT", str(Path.home() / "Code"))
LANES = _lanes_root()
DOCS = CODE / "Docs"


def _code_aliases():
    return tuple(dict.fromkeys((CODE, Path.home() / "Code", Path("~/Code"))))


CODE_ALIASES = _code_aliases()

REASON = ("Server lane guard: %s contains GitHub integration copies.  "
          "Do task edits, builds and scripts in %s/<Repo>/<seat>-<task>.  "
          "For mutating or opaque shell calls, start with an explicit "
          "cd /absolute/task/lane && command; native Bash hooks omit per-call workdir.  "
          "Read-only inspection, git fetch, fast-forward-only origin/main updates, "
          "and creation of a worktree under %s are allowed." % (CODE, LANES, LANES))
READ = {"pwd", "ls", "cat", "head", "tail", "wc", "stat", "file", "readlink",
        "realpath", "du", "diff", "cmp", "rg", "grep", "test", "[", "true",
        "echo", "printf"}
GIT_READ = {"status", "diff", "log", "show", "rev-parse", "show-ref",
            "for-each-ref", "ls-files", "ls-tree", "ls-remote", "describe"}
CONTROL = {";", "&&", "||", "|", "&", "\n"}

MAX_PAYLOAD_BYTES = 1 << 20
MAX_PAYLOAD_DEPTH = 40
MAX_PAYLOAD_NODES = 4096


def bounded_json(raw):
    """Decode a hook payload, refusing oversized or over-nested input."""
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise ValueError("hook payload exceeds the byte limit")
    data = json.loads(raw)
    nodes = [0]

    def walk(node, depth):
        nodes[0] += 1
        if depth > MAX_PAYLOAD_DEPTH or nodes[0] > MAX_PAYLOAD_NODES:
            raise ValueError("hook payload exceeds depth or node limits")
        if isinstance(node, dict):
            for value in node.values():
                walk(value, depth + 1)
        elif isinstance(node, list):
            for value in node:
                walk(value, depth + 1)

    walk(data, 0)
    return data


def _registry_path():
    if os.environ.get("FLEET_APPS_JSON"):
        return os.environ["FLEET_APPS_JSON"]
    for candidate in (BASE / "fleet-apps.json", BASE.parent.parent / "fleet-apps.json"):
        if candidate.is_file():
            return str(candidate)
    return str(BASE / "fleet-apps.json")


_CTX_CACHE: dict = {}


def context():
    if temp_guard is None:
        return None, None
    cache_key = (
        _registry_path(),
        str(Path.home()),
        tuple(os.environ.get(k) for k in ("AGENT_SEAT", "AGENT_LAUNCHER", "AGENT_LAUNCH_SEAT", "TMPDIR")),
    )
    if cache_key in _CTX_CACHE:
        return _CTX_CACHE[cache_key]
    env = {"FLEET_APPS_JSON": _registry_path()}
    for key in ("AGENT_SEAT", "AGENT_LAUNCHER", "AGENT_LAUNCH_SEAT", "TMPDIR"):
        if key in os.environ:
            env[key] = os.environ[key]
    if env.get("AGENT_LAUNCHER"):
        seat = env.get("AGENT_LAUNCH_SEAT", "")
    else:
        seat = env.get("AGENT_SEAT") or "CODEX"
    # This only chooses a local branch-prefix rule; it grants no fleet identity.
    try:
        ctx = temp_guard.make_context(env, home=str(Path.home()))
    except Exception:
        return None, None
    registered = ctx.registry.seat_by_name(seat) if seat else None
    out = (ctx, registered.primary_branch_prefix() if registered and not registered.retired else None)
    _CTX_CACHE[cache_key] = out
    return out


def path(value, cwd):
    value = os.path.expanduser(value)
    return (Path(value) if value.startswith("/") else Path(cwd) / value).resolve()


def within(value, root):
    return value == root or root in value.parents


def lexical_path(value, cwd):
    value = os.path.expanduser(value)
    return Path(os.path.abspath(Path(value) if value.startswith("/") else Path(cwd) / value))


def code_root():
    # Compare resolved targets with a consistently resolved root: a symlinked
    # Code root or parent must never make an integration path look unprotected.
    return Path(os.path.realpath(CODE))


def names_docs(value, cwd):
    target = lexical_path(value, cwd)
    return any(
        within(target, lexical_path(str(code_alias), cwd) / "Docs")
        for code_alias in CODE_ALIASES
    )


def docs_target(value, cwd):
    """Return true only for resolved targets safely contained by real Code/Docs."""
    code = Path(os.path.abspath(CODE))
    docs = code / "Docs"
    if CODE.is_symlink() or DOCS.is_symlink() or Path(os.path.realpath(CODE)) != code:
        return False
    if docs.exists() and (docs.is_symlink() or docs.resolve() != docs):
        return False
    target = path(value, cwd)
    if not within(target, docs):
        return False
    current = target
    while within(current, docs):
        if current.name.casefold() == ".git" or (current / ".git").exists():
            return False
        if current == docs:
            break
        current = current.parent
    return True


def protected_path(value, cwd):
    target = path(value, cwd)
    return within(target, code_root()) and not docs_target(value, cwd)


def blocked_target(value, cwd):
    return (names_docs(value, cwd) and not docs_target(value, cwd)) or protected_path(value, cwd)


def collector_output_target(value, cwd):
    root = Path(os.path.abspath(CODE)) / "Docs"
    if not docs_target(value, cwd) or path(value, cwd) != root:
        return False
    if not root.exists():
        return True
    if root.is_symlink() or not root.is_dir():
        return False
    for directory, child_dirs, child_files in os.walk(root, followlinks=False):
        current = Path(directory)
        if any(name.casefold() == ".git" for name in child_dirs + child_files):
            return False
        if any((current / name).is_symlink() for name in child_dirs + child_files):
            return False
    return True


def docs_operand(token, cwd):
    candidates = [token]
    # scan:allow(shell-token variable names, no credential)
    if "=" in token:
        candidates.append(token.split("=", 1)[1])
    return any(docs_target(candidate, cwd) for candidate in candidates if candidate and not candidate.startswith("-"))


def protected_token(token, cwd):
    spellings = {str(CODE), str(Path.home() / "Code"), "~/Code"}
    if any(spelling and spelling in token for spelling in spellings):
        return not docs_operand(token, cwd)
    if token.startswith("-") or "://" in token:
        return False
    return protected_path(token, cwd)


def docs_mutation_allowed(parts, cwd):
    if not parts:
        return False
    name = os.path.basename(parts[0])
    if name == "mkdir":
        operands = []
        for token in parts[1:]:
            if token in {"-p", "--parents", "--"}:
                continue
            if token.startswith("-") or not docs_target(token, cwd):
                return False
            operands.append(token)
        return bool(operands)
    if name in {"python", "python3"}:
        if len(parts) < 2 or os.path.basename(parts[1]) != "collect-repo-documents.py":
            return False
        script = path(parts[1], cwd)
        if not within(script, LANES) or not script.is_file():
            return False
        destinations = []
        for index, token in enumerate(parts[1:], 1):
            if token in {"--output-root", "--index-preview-root"} and index + 1 < len(parts):
                destinations.append(parts[index + 1])
            elif token.startswith(("--output-root=", "--index-preview-root=")):
                destinations.append(token.split("=", 1)[1])
        return any(token == "--output-root" or token.startswith("--output-root=") for token in parts) and bool(destinations) and all(collector_output_target(value, cwd) for value in destinations)
    return False


def git_allowed(args, cwd):
    # Global configuration injection can turn a read into arbitrary execution.
    while args and args[0] == "-C" and len(args) >= 3:
        cwd = str(path(args[1], cwd))
        args = args[2:]
    if not args:
        return False
    sub, rest = args[0], args[1:]
    if any(x == "--exec-path" or x.startswith("--exec-path=") for x in rest):
        return False
    if sub in GIT_READ:
        return not any(x in {"--output", "--ext-diff", "--textconv"} or
                       x.startswith("--output=") for x in rest)
    if sub == "config":
        return bool(rest) and rest[0] in {"--get", "--get-all", "--get-regexp", "--list", "-l"}
    if sub == "fetch":
        return set(rest) <= {"origin", "main", "--no-tags", "--tags", "--prune", "--quiet", "-q"}
    if sub in {"merge", "pull"}:
        return "--ff-only" in rest and set(rest) <= {"--ff-only", "origin", "main", "origin/main"}
    if sub == "worktree" and rest:
        if rest[0] == "list":
            return True
        if rest[0] == "add":
            values = rest[1:]
            pos = []
            i = 0
            while i < len(values):
                if values[i] in {"-b", "-B"}:
                    prefix = context()[1]
                    if values[i] == "-B" or i + 1 >= len(values) or not prefix or not values[i + 1].startswith(prefix + "/"):
                        return False
                    i += 2
                elif values[i] in {"--detach", "--no-checkout", "--lock"}:
                    i += 1
                elif values[i].startswith("-"):
                    return False
                else:
                    pos.append(values[i])
                    i += 1
            return bool(pos) and within(path(pos[0], cwd), LANES) and path(pos[0], cwd) != LANES
    return False


def _sed_readonly(args):
    # Only `sed -n SCRIPT [FILE...]` with inline scripts is classifiable.
    # Any option beyond -n, -e and --expression= (such as -i or -f) is
    # refused, and every script - not just the first operand - is checked
    # for sed's e/w/W commands and the s///w write flag.
    if not args or args[0] != "-n":
        return False
    scripts = []
    i = 1
    while i < len(args):
        token = args[i]
        if token == "-e" and i + 1 < len(args):
            scripts.append(args[i + 1])
            i += 2
        elif token.startswith("--expression="):
            scripts.append(token.split("=", 1)[1])
            i += 1
        elif token.startswith("-") and token != "-":
            return False
        else:
            if not scripts:
                scripts.append(token)
            i += 1
    if not scripts:
        return False
    command_or_write = re.compile(r"(?:^|[;{}])\s*[ewW](?:\s|$)|s(.).*\1.*\1[0-9a-zA-Z]*w")
    return not any(command_or_write.search(script) for script in scripts)


def readonly(parts, cwd):
    if not parts:
        return True
    name = os.path.basename(parts[0])
    if name == "git":
        return git_allowed(parts[1:], cwd)
    if name == "sed":
        return _sed_readonly(parts[1:])
    if name not in READ:
        return False
    return not any(x in {"--pre", "--hostname-bin", "--include-zero", "--files-with-matches=exec"} or
                   x.startswith(("--pre=", "--hostname-bin=")) for x in parts[1:])


def shell_reason(command, cwd):
    # The vendored fleet parser handles compound temp checkouts and shell variables.
    if temp_guard is None:
        # A missing vendored fleet_lanes is a broken install, not a call the guard cannot
        # classify:  the adapters fail open on a broken install, and the shared guard
        # matches them instead of denying every shell call with a misleading reason.
        return None
    ctx = context()[0]
    if ctx is None:
        return REASON
    decision = temp_guard.evaluate({"tool_name": "Bash", "cwd": cwd,
                                    "tool_input": {"command": command}}, ctx)
    if decision.action == temp_guard.DENY:
        return REASON
    lex = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    # Keep comments as ordinary conservative tokens so their newline remains
    # visible; shlex comment handling otherwise swallows that command boundary.
    lex.commenters = ""
    tokens = []
    for token in lex:
        if re.fullmatch(r"[;&|\n]+", token):
            tokens.extend(re.findall(r"&&|\|\||[;&|\n]", token))
        else:
            tokens.append(token)
    # Substitution, heredocs and interpreter bodies cannot be safely classified.
    mentions_code = protected_path(cwd, "/") or any(protected_token(t, cwd) for t in tokens)
    opaque = any(x in command for x in ("$(", "`", "<<", "${", "<(", ">("))
    if mentions_code and opaque:
        return REASON
    chunks, chunk = [], []
    for token in tokens:
        if token in CONTROL:
            chunks.append((chunk, token))
            chunk = []
        else:
            chunk.append(token)
    chunks.append((chunk, None))
    explicit_cwd = False
    for parts, separator in chunks:
        if not parts:
            continue
        if any(
            names_docs(candidate, cwd) and not docs_target(candidate, cwd)
            for token in parts
            for candidate in ([token.split("=", 1)[1]] if "=" in token else [token])
            if candidate and not candidate.startswith("-")
        ):
            return REASON
        if parts[0] == "cd":
            args = parts[1:]
            if args and args[0] == "--":
                args = args[1:]
            if len(args) != 1 or not args[0].startswith("/") or "$" in args[0] or separator != "&&":
                return REASON
            cwd = str(path(args[0], cwd))
            explicit_cwd = not protected_path(cwd, "/")
            continue
        relevant = protected_path(cwd, "/") or any(protected_token(t, cwd) for t in parts)
        docs_relevant = docs_target(cwd, "/") or any(docs_operand(t, cwd) for t in parts)
        # Every explicit redirection targeting an integration tree is a write.
        for i, t in enumerate(parts[:-1]):
            # A variable-expanded target (`$HOME/Code/...`) cannot be classified as a
            # path here, so a redirect into one is denied like the opaque forms above.
            if ">" in t and ("$" in parts[i + 1] or protected_token(parts[i + 1], cwd)):
                return REASON
        if relevant:
            if any(t in {"(", ")", ">", ">>", "<>", ">&", "&>"} for t in parts):
                return REASON
            if not readonly(parts, cwd):
                return REASON
        if docs_relevant and not readonly(parts, cwd) and not docs_mutation_allowed(parts, cwd):
            return REASON
        # Codex 0.160 normalizes unified-exec hooks to {command} and loses
        # workdir.  Never assume the session cwd is the shell's effective cwd.
        if opaque or not readonly(parts, cwd) or any(">" in t for t in parts):
            if not explicit_cwd:
                return REASON
        if separator in {"|", "&", "||"}:
            explicit_cwd = False
        # Even a command launched in a lane must put fleet worktrees in lanes.
        if os.path.basename(parts[0]) == "git" and "worktree" in parts and "add" in parts:
            if not git_allowed(parts[1:], cwd):
                return REASON
    return None


def evaluate(payload):
    if not isinstance(payload, dict):
        return REASON
    tool = payload.get("tool_name", "")
    if not isinstance(tool, str):
        return REASON
    inputs = payload.get("tool_input", {})
    if not isinstance(inputs, dict):
        inputs = {"command": inputs}
    cwd = inputs.get("workdir") or inputs.get("cwd") or payload.get("cwd") or "/"
    if not isinstance(cwd, str):
        return REASON
    command = inputs.get("command", inputs.get("cmd", ""))
    if tool in {"apply_patch", "Edit", "Write"}:
        if tool in {"Edit", "Write"}:
            target = inputs.get("file_path", inputs.get("path"))
            return REASON if not isinstance(target, str) or blocked_target(target, cwd) else None
        if not isinstance(command, str):
            return REASON
        for target in re.findall(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", command, re.M):
            if blocked_target(target, cwd):
                return REASON
        return None
    if tool in {"Bash", "exec_command", "shell", "shell_command"}:
        if not isinstance(command, str):
            return REASON
        return shell_reason(command, cwd)
    return None


def main():
    try:
        reason = evaluate(bounded_json(sys.stdin.buffer.read(MAX_PAYLOAD_BYTES + 1)))
    except Exception:
        reason = "Server lane guard could not classify this call.  Use a task lane and a simpler command."
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                         "permissionDecision": "deny", "permissionDecisionReason": reason}}))


if __name__ == "__main__":
    main()
