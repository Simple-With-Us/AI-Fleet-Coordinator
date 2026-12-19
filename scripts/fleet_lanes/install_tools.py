"""Install the lane tools and the temp-checkout guard hook from a STABLE copy, wire the hook into each
platform that has a hook surface, and PROVE the install works.

Why a stable copy.  A hook that lives inside a lane breaks when the lane retires.  One that lives in
~/Code/AI-Fleet-Coordinator goes stale, because that tree lags main.  So `apply tools` copies the
package into one directory the owner never edits, and every hook command points at a shim there.

Why a proof.  The guard fails open on every error (see lane_guard_hook.py), so a broken install
looks exactly like a working one: exit 0, no output.  `verify` therefore never trusts that an entry
exists.  It takes the hook command string back OUT of the platform's config file, runs it the way a
shell would with a payload the guard must deny, asserts the deny bytes of that platform's format,
runs a payload it must allow, and asserts empty stdout.  A command that cannot be found, exits
non-zero, times out, or prints nothing is a FAIL.

    cd scripts
    python3 -m fleet_lanes.install_tools plan   [--home H] [PLATFORM ...]         # read-only
    python3 -m fleet_lanes.install_tools apply  [--home H] tools | PLATFORM ... | all
    python3 -m fleet_lanes.install_tools verify [--home H] [tools | PLATFORM ... | all]
    python3 -m fleet_lanes.install_tools --self-test

PLATFORM is claude, codex, grok, antigravity, cursor, minimax (alias mm), muse, clutch, kimi, copilot, opencode
or fx.  The first five get a hook entry in their config file.  minimax is a plugin DIRECTORY that this tool owns:
MiniMax Code reads no settings
file for hooks, it loads them from a real directory under ~/.minimax/plugins/<name>/ (a symlink is skipped), so `apply
minimax` writes ~/.minimax/plugins/fleet-guard/ (.claude-plugin/plugin.json and hooks/hooks.json: PreToolUse, matcher
Bash|Read|Write|Edit|bash|read|write|edit, its own minimax-guard-hook), refuses a directory it did not write, and `verify minimax` runs the command
it reads back out of that hooks.json.  muse is different: Muse Code takes hooks from a PLUGIN, so `apply tools` writes a plugin
bundle into the stable dir (with everything else, atomically), `plan muse` shows it and the OWNER ACTIONS
that finish the job, `apply muse` is `apply tools` (the bundle is part of the stable copy, and an unchanged
copy is left alone) followed by those actions, and `verify muse` runs the hook the way Muse does.  This tool
never edits Muse's config, and the only muse it runs is `muse plugins validate` inside the muse verify (a bare
`verify`, `verify muse`, `apply muse` unless --no-verify, and --self-test, each when muse is on PATH): the muse
found on PATH, with HOME, the XDG dirs, TMPDIR and Muse's credential path inside a throwaway dir, none of the
caller's XDG_ or MUSE_ variables except the plugin switch, and MUSE_NO_AUTO_UPDATE=1 and MUSE_LOGIN=0 (see
muse_validate_env).  That is confined, not proven read-only: the launcher still runs from its own install dir.
`all` is `tools` plus the five config platforms plus minimax (an own directory, no owner step afterwards), plus
copilot, opencode and fx.  `apply` needs a target; `plan` defaults to all plus muse, clutch
and kimi, and `verify` the same.

copilot, opencode and fx (AFC-387).  copilot is a fleet-owned file, ~/.copilot/hooks/fleet-lane-guard.json
(version 1, hooks.PreToolUse, matcher Bash, the fleet hook with --format claude and timeoutSec 5); this tool never
edits ~/.copilot/settings.json, and whether Copilot fires a preToolUse hook at all is UNVERIFIED on this Mac, so the
live proof is owner-gated (the CLI is installed, and Jay starts a new session) and `verify copilot` ends with a SKIP for it.  opencode is a
local V2 TypeScript plugin in the stable dir (opencode-plugin/index.ts) whose DIRECTORY is listed in the
plugins array of ~/.config/opencode/opencode.json (of $XDG_CONFIG_HOME/opencode/opencode.json when the environment names
an XDG root, and of each other engine's own opencode.json on the host:  OPENCODE_ENGINES).  It registers tool execute.before and throws to deny;
OpenCode surfaces the throw to the model without running the tool.  The empty-allow contract and a live
deny were both proven in a running v2.1.1 session (2026-10-22), and a live deny again by hand on 2026-12-17; `verify` re-proves neither and says so.  fx has NO hook surface at
all: `plan fx` prints a prepared compensating control (a static permission.bash deny list over the temp-destination
shapes, with permission_mode moved off yolo) for the owner to merge by hand, this tool never writes ~/.fx, and
`verify fx` is a FAIL (UNSUPPORTED) with the blocker recorded until Jay approves that control or an exception.

The fleet hook.  `fleet-guard-hook` (fleet_lanes/fleet_guard_hook.py) is the lane guard AND the secret guard in one
command:  the lane guard, then the secret guard (scripts/hooks/secret-guard-pretooluse.py, copied into the stable dir
as fleet_lanes/secret_guard.py: any `ps`, a dump of a secret-bearing file, an authorization value in arguments, a
byte-dump of a key variable), and the first deny wins.  Its shell prefilter is the lane guard's trigger words plus the
words without which no secret-guard rule can fire (SECRET_WORDS, and a `ps` followed by white space), so an ordinary
shell call is answered in `sh` without starting Python.  The harnesses that were added after the first five use it: MiniMax Code (its plugin's hooks.json runs it), Muse Code (its plugin wrapper runs it), and
clutch and kimi, which are marked blocks in a file this tool does not own.  Claude Code and Codex already run the
secret guard as a hook of their own, so they keep `lane-guard-hook` alone.

clutch and kimi.  Each is ONE marked block (`# fleet:begin hooks-fleet-guards` ... `# fleet:end hooks-fleet-guards`)
and nothing outside it is touched:
    clutch  ~/.clutch/dsh/cordis.patch.yml   an `- insert:` entry that mounts @deepseek-ai/dsh-hooks-claude-code with
            configPath = <stable>/clutch/hooks.json (a fleet-only hooks.json, matcher `bash`; never ~/.claude/settings.json,
            which carries Claude-only hooks).  A profile with `patchReload: live` (clutch-web's `web`) watches this file,
            so every write is a live deploy into the running engine; a `startup` profile reads it at its next start.  An
            empty or comment-only patch makes the engine exit, so before it writes, `apply clutch` (1) refuses unless each
            plugin package resolves under the real ~/.clutch/dsh/profiles/node_modules (the engine repairs a dangling link
            only when it boots: restart clutch-web first), and (2) runs the pinned `dsh --profile P --dump-config` on a
            scratch copy of the profiles (dsh_check), a merge-and-parse check, not a plugin load.
    kimi    ~/.kimi-code/config.toml          a `[[hooks]]` entry (event PreToolUse, matcher Bash, the fleet hook with
            `--format kimi`: exit code 2 with the reason on stderr, which Kimi Code documents).  Kimi rewrites its own
            config without comments, so the entry is found by its content, never by the markers (toml_hooks).  When tomllib
            exists the new file must parse, and `kimi doctor` (on PATH, else ~/.kimi-code/bin/kimi) must accept a scratch
            copy of it; with no kimi binary the write is refused unless --no-kimi-check is given.
Neither is in `all`, because each belongs to a tool the owner may not run.  `apply clutch` and `apply kimi` run
`apply tools` first, like muse.  Whether the tool then FIRES the hook is not visible from here (UNVERIFIED): the live
proof is to ask the tool for a `ps` in a new session.

Options (a subcommand accepts the ones that make sense for it):

    --home H            read and write under H instead of $HOME (tests and demos use a temp fake home).
                        H must be an existing directory; an empty value is a usage error (exit 64), never
                        the real home
    --stable-dir D      stable dir, default <home>/apps/lane-tools
    --source S          directory that contains fleet_lanes/, default the checkout this runs from
    --registry F        fleet-apps.json to install, default the one beside the source
    --sha SHA           source sha to record in VERSION, default `git rev-parse HEAD` of the source
    --timeout SEC       per-probe timeout, default 5
    --no-minimal-path   probe once, not also under PATH=/usr/bin:/bin:/usr/sbin:/sbin
    --no-verify         (apply) skip the verify that normally follows
    --strict            (apply, verify) a WARN counts as a failure.  For codex it can never pass: the
                        trust record's hash is not recomputed, so `trust` is always at best a WARN
    --replace-extra     (plan, apply) tools: also delete files in an existing stable dir that this tool
                        never writes.  The dir must still be one this tool wrote (see Safety)
    --follow-symlinks   (plan, apply) platforms: write through a config symlink that resolves outside
                        --home.  Without it such a link is refused
    --no-git-shim-link  (plan, apply, verify) tools: do not link the git shim as <home>/.local/bin/git.
                        Without the flag `apply tools` makes that link when .local/bin exists and leaves any
                        other `git` there alone; with it the link is neither made nor replaced nor checked

Layout written under --home (default $HOME):

    apps/lane-tools/                  the stable dir (--stable-dir overrides)
        fleet_lanes/*.py              the package, no tests
        fleet-apps.json               the registry the shims point FLEET_APPS_JSON at
        VERSION                       sha=, package=, files=, tree= (digest of every file above)
        lane-guard-hook               executable shim; takes --format FMT, reads the hook JSON on stdin
        claude-file-guard-hook        executable shim for Claude Code's file tools (fleet_lanes/claude_file_guard_hook.py,
                                      the seat-neutral policy in fleet_lanes/file_guard.py); no prefilter
        shims/git                     the git shim (AFC-618), linked onto PATH by the line below
        opencode-plugin/index.ts      the OpenCode guard plugin, listed by directory in each opencode.json
        muse-seat                     executable shim: AGENT_SEAT=MC and AGENT_TAG=MC, then the real `muse`
        muse-plugin/fleet-lane-guard/ the Muse Code plugin bundle (.muse-plugin/plugin.json, hooks/lane-guard.sh)
    apps/lane                         executable shim for `python3 -m fleet_lanes.lane`; written only when
                                      the package has lane.py, so it can never be a dead command
    .local/bin/git -> apps/lane-tools/shims/git
                                      a symlink, so a script, a subprocess or a platform with no hook runs the shim.
                                      Made only when .local/bin is already there (it is on PATH for a login shell
                                      and for the units server_working_dirs.py writes); a `git` there that is not
                                      this tool's link is never replaced (`plan` REFUSES it)

Both shims run `/usr/bin/env python3 -I -c ...`.  `-I` drops the working directory and every PYTHON*
variable, so a lane that has its own half-edited fleet_lanes in the cwd (scripts/ for example) can
never shadow the installed copy.  No `-B`: Python writes __pycache__ into the stable dir on first use,
which keeps the per-Bash-call hook fast, and the tree digest ignores it.  The hook shim finds its
own directory from $0, so the staged copy can be proven before it is swapped in.

The hook shim also has a shell PREFILTER, because starting Python costs about 0.2 s on a loaded machine and
the hook runs on every Bash call on five platforms.  The guard itself returns early unless a command holds one
of a few words (guard._TRIGGER).  The shim reads the payload with the shell and, when it holds none of those
words, exits 0 with no output without starting Python.  The words are COPIED from guard.py when the shim is
generated (`read_guard_facts`: the imported guard for this checkout, the syntax tree of guard.py for any other
tree), never typed here; if _TRIGGER is not a plain alternation of lower-case literal words compiled with exactly
re.IGNORECASE, the shim gets no prefilter and `plan` and `apply` say so.  The match is a superset of the guard's
own: every word in any ASCII letter case (bracket pairs, so no `tr`), a JSON `\\u` escape (it can spell any
letter), and the three non-ASCII characters that re.IGNORECASE folds onto a trigger letter (U+0130, U+0131,
U+212A).  It compares bytes: the shim sets LC_ALL=C before it reads the payload, because in a multibyte locale
such as ja_JP.SJIS bash and zsh read an ASCII letter after a UTF-8 character as part of that character, and puts
the caller's LC_ALL back (set, empty or unset) before Python starts.  A payload over guard.MAX_COMMAND_CHARS skips
the match.  Whatever is not provably free of a trigger word reaches Python as the original bytes, so the answer is
the guard's, byte for byte.  A NUL byte cannot live in a shell variable and is dropped; NUL is not valid JSON, so
the guard allowed that payload anyway.  `verify` proves deny through the installed shim, and fails on a shim
whose patterns match nothing.

The hook shim resolves the fleet roots itself.  A hook process often inherits no profile (a systemd unit, a
tool that clears the environment, a session started from a bare shell), and on a server host the integration
trees and the apps folder live on a volume while the root account has no ~/Code and no ~/apps.  So the shim
reads FLEET_CODE_ROOT, FLEET_APPS_ROOT and FLEET_LANES_ROOT, then the home directory, then the volume the
host names in FLEET_SERVER_VOLUME, and takes the first candidate whose directory is there:  the rule
scripts/fleet_lanes/server_working_dirs.py uses.  The volume is baked into the shim as the default when the
shim is generated, because its path is host configuration and never lives in this repository.  The guard
reads the roots from the environment, so the shim exports the three variables before Python starts.

The registry in the stable dir names THIS host's roots.  The copy of fleet-apps.json the shims point
FLEET_APPS_JSON at keeps every app and every seat byte for byte, and only the two root values are the host's
own, so scripts/disk-janitor.sh looks for checkouts where they are.  The repository's own fleet-apps.json is
never rewritten:  it is the Mac's record.

The Muse Code plugin.  Muse rejects a `matcher` on a plugin hook, so its hook runs on EVERY tool call.  The
bundle's hooks/lane-guard.sh therefore exits 0 at once only when it can PROVE from the raw bytes that the guards
will not see a shell call or a Muse file call: the top-level tool key the guards read (tool_name, or toolName
when there is no tool_name) occurs exactly once, in the first 4096 bytes, with nothing nested or escaped before
it, and holds a string with none of the shell tool words and none of Muse's file tool words after it.
Everything else (no tool key, a null one, one that only occurs nested or as a value, duplicates, odd spacing,
a `\\u` escape) goes to the stable fleet-guard-hook with --format muse as the original bytes (the Claude deny
shape; an allow is empty stdout and exit 0), so the guards decide.  It matches bytes under LC_ALL=C like the shim.  Muse runs hooks outside its sandbox with a
cleared environment, so every path in the bundle is absolute.  UNVERIFIED: whether MUSE_EXPERIMENTAL_PLUGINS=1
is required, whether a running session picks up an approved plugin, whether `muse plugins install` (it copies the
bundle into its cache) keeps the absolute command, and that Muse puts tool_name before any nested object (if it
does not, every call reaches the shim, which is correct and slower).

muse-seat starts Muse Code as seat MC: it sets AGENT_SEAT=MC and AGENT_TAG=MC and execs the real `muse` that
`command -v muse` finds.  It refuses (exit 127, a message on stderr) when there is no muse, when the muse it
finds is the wrapper itself, and when muse-seat already ran in this chain of processes (it exports
_MUSE_SEAT_ACTIVE), which catches a wrapper script named muse that starts muse-seat again.  So inside a session
muse-seat started, run `muse` itself; AGENT_SEAT is already MC there.

Minimum Python is 3.9, the `/usr/bin/python3` of macOS, which GUI-launched agent apps resolve under
a minimal PATH.  This module and the whole hook import path (layout, guard, lane_guard_hook) are 3.9
safe: no match, no `X | Y` outside annotations, no tomllib, no dataclass(slots=).

Safety:
  * `plan` is read-only.  It prints only OUR entry of a hooks list (a diff of it) and the number of
    other hooks, which are never shown, so a command line with a credential cannot reach the screen.
    The rest of a config file (settings.json has an `env` block) is never printed either.
  * The stable dir is replaced as a whole, so it is owned only if it is empty, or if its VERSION has the
    `sha=` and a 64-hex `tree=` line, its lane-guard-hook carries this tool's generated mark, and every
    entry in it is a file this tool writes (VERSION, fleet-apps.json, lane-guard-hook,
    fleet_lanes/*.py, fleet_lanes/rules/*).  Anything else is a foreign dir and is refused, whatever else it contains: a project
    with its own VERSION file is not a stable dir.  `--replace-extra` waives only the last rule.  A dir that
    holds `.git`, the source, the registry or the home is refused with or without it.  `plan` prints
    `WILL DELETE n files` for what the replacement removes.
  * A config file is touched only when it parses as a JSON object and a rewrite preserves it.  Duplicate
    keys, NaN and Infinity, and numbers that would change value (1e999, 1e-400, more digits than a double)
    are refused, never reformatted.  `verify` reads duplicates the way the platform does (the last wins) and
    fails only on the numbers the platform's own parser rejects.  A read-only config (mode without the owner
    write bit) is refused unless the hook is already in it.
  * A symlinked config is written through when it resolves inside --home.  One that resolves outside is
    refused unless `--follow-symlinks`, and `plan` prints `symlink -> <real path>`.  A dangling link, in
    the file or any directory above it, is always refused: writing would create its target's directories.
  * Backup `<file>.bak-lane-guard-<stamp>` (original bytes and mode) first, then an atomic replace from a
    temp file in the same directory.  The original is re-read just before the replace and the write
    aborts if it changed (Claude Code rewrites settings.json itself).  Nothing changed, nothing written:
    a second apply makes no new backup.
  * Merges only append.  Codex records trust by position (hooks.json:pre_tool_use:<group>:<hook>),
    so existing hooks keep their trust and the new hook is the last group.  An entry that is `updated`
    changes the hook, so its old trust record is stale; apply says so.
  * `apply PLATFORM` refuses unless the installed shim passes the probes for that platform's own format
    right now, in every run (the command line never skips this, also under `apply all`).  `apply tools`
    stages the new copy, probes the staged copy in every supported format, and swaps it in only if all pass.
  * `verify` is not just the probes.  The probes run the hook command directly, so they cannot see that
    the platform will not run it.  It also FAILs on `disableAllHooks: true` and on the guard's kill switch
    (FLEET_LANE_GUARD, off values from guard.py) in the config's env block, WARNs when the caller's own
    environment has the switch, and for Codex FAILs on `[features] hooks` that is not true.
    UNVERIFIED: that Claude passes the settings env block to hook processes.
  * Nothing here creates a .janitor-keep marker.

Exit codes: 0 success, 1 a FAIL or a refusal, 64 usage error (matches the doctor).  A platform that is
named on the command line and is not installed exits 1; the same platform reached through `all` is
reported and skipped.

Tests: fleet_lanes/tests/test_install_tools.py.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import copy
import ctypes
import difflib
import fcntl
import functools
import grp
import hashlib
import json
import math
import os
import pwd
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from . import cordis_patch as CP
from . import dsh_check as DC
from . import marked_block as MB
from . import toml_hooks as TH

__all__ = [
    "ALLOW_COMMAND",
    "ALL_KEYS",
    "DENY_COMMAND",
    "EXIT_FAIL",
    "EXIT_OK",
    "EXIT_USAGE",
    "HOOK_NAME",
    "OPENCODE_ENGINES",
    "PLATFORMS",
    "SUPPORTED_KEYS",
    "Check",
    "Paths",
    "Platform",
    "Refused",
    "Source",
    "apply_platform",
    "apply_tools",
    "apply_zcode_seat_default",
    "build_files",
    "check_deny_output",
    "git_shim_link_state",
    "guard_switch",
    "hook_command",
    "host_paths",
    "main",
    "make_paths",
    "opencode_roots",
    "opencode_wiring",
    "plan_platform",
    "plan_tools",
    "plan_zcode_seat_default",
    "probe_payload",
    "render_hook_shim",
    "render_lane_shim",
    "render_zcode_bashrc_block",
    "render_zcode_seat_shim",
    "resolve_source",
    "self_test",
    "verify_platform",
    "verify_tools",
    "verify_zcode_seat_default",
]

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 64

PACKAGE = "fleet_lanes"
RULES_DIRNAME = "rules"  # the templates install_rules reads beside itself;  they travel with the package
HOOK_NAME = "lane-guard-hook"
MINIMAX_HOOK_NAME = "minimax-guard-hook"
# Claude Code's file guard (fleet_lanes/claude_file_guard_hook.py over file_guard.py).  It is a second PreToolUse
# group in ~/.claude/settings.json, beside the shell group that runs lane-guard-hook, so the shell group and its
# prefilter stay exactly as they are.  No prefilter: every file path needs Python.
CLAUDE_FILE_HOOK_NAME = "claude-file-guard-hook"
CLAUDE_FILE_MATCHER = "Read|Write|Edit|MultiEdit|NotebookEdit"
CLAUDE_FILE_TOOLS = ("Read", "Write", "Edit", "MultiEdit", "NotebookEdit")
# Z Code's file-guard tools and matcher.  ApplyPatch is the tool name Z Code delivers for a Write or an
# Edit (the runtime aliases Write and Edit to ApplyPatch), so its matcher names it.
ZCODE_FILE_TOOLS = ("Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "ApplyPatch")
ZCODE_FILE_MATCHER = "Read|Write|Edit|MultiEdit|NotebookEdit|ApplyPatch"
CLAUDE_FILE_HOOK_TIMEOUT_S = 10  # seconds.  A timeout fails open, and this hook starts Python on every file call
FLEET_HOOK_NAME = "fleet-guard-hook"  # the lane guard and the secret guard in one command
SECRET_GUARD_MODULE = "secret_guard.py"  # fleet_lanes/secret_guard.py in the stable copy
SECRET_GUARD_SOURCE = ("hooks", "secret-guard-pretooluse.py")  # under the source's scripts dir
CLUTCH_HOOKS_FILE = "clutch/hooks.json"  # the fleet-only hooks.json Clutch's bridge plugin reads
CLUTCH_PATCH_REL = ".clutch/dsh/cordis.patch.yml"
KIMI_CONFIG_REL = ".kimi-code/config.toml"
# MiniMax Code reads no settings file for hooks.  It loads them from a local plugin, a REAL directory (a symlink is
# skipped) under ~/.minimax/plugins/<name>/.  This tool owns that one directory outright.
MINIMAX_PLUGIN_ID = "fleet-guard"
MINIMAX_PLUGIN_REL = ".minimax/plugins/" + MINIMAX_PLUGIN_ID
MINIMAX_MANIFEST_FILE = (
    ".claude-plugin/plugin.json"  # the Claude-compatible flavour: matchers see Claude tool names
)
MINIMAX_HOOKS_FILE = "hooks/hooks.json"  # the default hooks path of that flavour
MINIMAX_HOOK_TIMEOUT_S = (
    10  # seconds, 1 to 10 (MiniMax's range).  A timeout fails OPEN, so the top of the range
)
PLATFORM_ALIASES = {
    "mm": "minimax",
    "z-code": "zcode",
    "zc": "zcode",
}
COPILOT_HOOKS_REL = ".copilot/hooks/fleet-lane-guard.json"  # a fleet-owned file; ~/.copilot/settings.json is not ours
OPENCODE_CONFIG_REL = ".config/opencode/opencode.json"
# OpenCode reads its config from `$XDG_CONFIG_HOME/opencode/` when the environment names an absolute XDG root, and from
# `~/.config/opencode/` otherwise (read from the v2.1.1 binary:  `process.env.XDG_CONFIG_HOME || ~/.config`, then the app name).
ENV_XDG_CONFIG_HOME = "XDG_CONFIG_HOME"
OPENCODE_PLUGIN_FILE = "opencode-plugin/index.ts"  # relative to the stable dir; the config entry is its directory
OPENCODE_LEGACY_PLUGIN_FILE = "opencode-plugin/fleet-lane-guard.ts"  # written by earlier releases; replaced on apply
OPENCODE_PLUGIN_ID = "fleet-lane-guard"
FX_BLOCKER = (
    "UNSUPPORTED: fx has no hook, plugin or extension surface in the CLI (fx --help and the published docs index "
    "name none), so the lane guard cannot run there.  The only enforcement surface is static permission rules in "
    "~/.fx/settings.json, which cannot resolve d=$(mktemp -d), cannot read a repo's fleet status, and cannot see "
    "through a bash -c layer, all of which guard.py handles.  FX stays RED until Jay approves the prepared "
    "compensating control (plan fx prints it) or approves an exception"
)
BLOCK_NAME = "hooks-fleet-guards"
BLOCK_TOOL = "fleet_lanes.install_tools"
LANE_NAME = "lane"
STABLE_DIRNAME = "lane-tools"
# The volume a server host keeps the apps folder on when the home directory holds
# no copy of it.  The owner asked for the /root aliases to be removed on 2026-10-25,
# so an install there must write to the volume and not create a new apps folder
# under the home.  The volume's path is not in this repository:  the host names it
# in the environment, and a host that names none has no volume, so the copy under
# the home is the only fallback there is.
ENV_SERVER_VOLUME = "FLEET_SERVER_VOLUME"
# The environment variable that names each of the host's roots:  the integration trees (Code) and the
# apps folder (apps).  The generated hook shims read them, and the lane tools read all three roots.
ROOT_ENV_VARS = {"Code": "FLEET_CODE_ROOT", "apps": "FLEET_APPS_ROOT"}
REGISTRY_NAME = "fleet-apps.json"
VERSION_NAME = "VERSION"
GENERATED_MARK = "Generated by fleet_lanes.install_tools"
REQUIRED_MODULES = (
    "__init__.py",
    "layout.py",
    "placement.py",
    "temp_build.py",  # guard.py imports it for the temp-build rule
    "guard.py",
    "lane_guard_hook.py",
    "fleet_guard_hook.py",
    "minimax_guard_hook.py",
    "file_guard.py",
    "claude_file_guard_hook.py",
    "muse_file_guard_hook.py",
)
LANE_MODULE = "lane.py"
EXCEPTIONS_FILE = "placement-exceptions.json"
GIT_SHIM_FILE = "shims/git"
# Where `apply tools` links the git shim:  `<home>/.local/bin/git` -> `<stable>/shims/git`.  That folder is the one the units
# scripts/fleet_lanes/server_working_dirs.py writes put on PATH (`{home}/.local/bin` after `{home}/.opencode/bin`, ahead of
# /usr/bin) and a login shell's profile does the same, so a link there is the shim a script, a subprocess or a platform with no
# hook really runs.  The link is made only when the folder is already there:  the installer never creates a PATH folder and never
# edits a dotfile.  A `git` that is not this tool's link at that path is left alone (plan REFUSES it).
USER_BIN_REL = (".local", "bin")
GIT_SHIM_LINK_NAME = "git"
# Tools that can start a checkout on Claude Code besides Bash:  a spawn or EnterWorktree (isolation), and the Desktop Commander
# and terminal shells, whose commands the Bash-only matcher never saw.
CLAUDE_MATCHER = (
    "Bash|Agent|Task|EnterWorktree"
    "|mcp__.*desktop-commander.*__start_process|mcp__terminal__run_in_terminal"
)
AG_GROUP = "lane-guard"
GROK_FILE = "lane-guard.json"

# Muse Code takes hooks from a PLUGIN, not from a settings file.  The bundle and the seat shim are
# written into the stable dir by `apply tools`, with everything else, so they are swapped in atomically.
MUSE_SEAT_NAME = "muse-seat"
MUSE_PLUGIN_ID = "fleet-lane-guard"
MUSE_PLUGIN_DIR = "muse-plugin/" + MUSE_PLUGIN_ID  # relative to the stable dir
MUSE_MANIFEST = MUSE_PLUGIN_DIR + "/.muse-plugin/plugin.json"
MUSE_WRAPPER = MUSE_PLUGIN_DIR + "/hooks/lane-guard.sh"
MUSE_SEAT_TAG = "MC"  # AGENT_SEAT and AGENT_TAG for Muse Code
# Muse's native file tools (muse_file_guard_hook's map, bare names).  The Muse wrapper and the fleet
# hook shim treat any of these words anywhere after the tool key -- in any letter case, as a superset of
# the adapter's own matching -- as "not provably inert", so such a call always reaches Python.
MUSE_FILE_TOOL_WORDS = ("read_file", "write_file", "edit_file")
_MUSE_FILES = (MUSE_SEAT_NAME, MUSE_MANIFEST, MUSE_WRAPPER)
MUSE_EXPERIMENTAL_ENV = "MUSE_EXPERIMENTAL_PLUGINS"

# The Z Code Bash-tool seat default.  The Z Code CLI bakes a shell snapshot once per session start that
# captures PATH and shell functions from ~/.bashrc but no plain env exports, so a Z Code Bash-tool shell
# never sees a seat declared with `export AGENT_SEAT=ZC` in the profile.  The declaration travels two
# ways instead:  a directory of shims that sits at the FRONT of PATH (each shim sets AGENT_SEAT=ZC for
# a Z Code shell that has no seat yet, then execs the real tool), and a guarded export block in
# ~/.bashrc for the interactive shells where the snapshot PATH does not apply.  Both are defaults,
# never overrides:  a launcher assignment (AGENT_LAUNCH_SEAT), an existing AGENT_SEAT or a chat tag
# (AGENT_TAG) always wins, and a process outside a Z Code session passes through with no seat.  The
# shims are all-or-nothing:  when one of the tools is not on PATH at apply time, none of them is
# written, because a PATH-fronted directory with a hole in it would be worse than none.
ZCODE_SEAT_BIN_DIRNAME = ".fleet-zcode-seat-bin"
ZCODE_SEAT_TOOLS = ("simple-chat", "simple-board", "recall", "simple-git")
ZCODE_SEAT_TAG = "ZC"  # AGENT_SEAT for Z Code; the same seat the hook commands carry
ZCODE_SEAT_BLOCK_NAME = "fleet: Z Code Bash-tool seat default"
# The hand-written predecessor of the marked block on a host that already had the fix (it carries no
# GENERATED_MARK, so a re-apply replaces the whole region instead of stacking a second copy).
ZCODE_SEAT_HAND_BEGIN = "# --- fleet: Z Code session seat declaration"
ZCODE_SEAT_HAND_END = "# --- end fleet: Z Code session seat declaration"

HOOK_TIMEOUT_S = 5  # timeout written into each platform config (seconds)
MUSE_HOOK_TIMEOUT_MS = 15000  # Muse runs the wrapper on EVERY tool call; three times the others, because a timeout's outcome is unknown
PROBE_TIMEOUT_S = 5.0  # per probe subprocess
MINIMAL_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"  # what a GUI-launched app typically has
BACKUP_TAG = "bak-lane-guard"
BACKUP_MODE = 0o600  # a backup is owner-only whatever the original's mode

# The probe commands.  They are the fixture rows `spec-gh-hoghunter` (deny) and `spec-third-party`
# (allow) of tests/fixtures_guard.py, copied here because the stable dir has no tests.  The test
# module asserts they still equal those rows.  The allow command gets past the guard's trigger
# regex, so the evaluator really runs and decides.
DENY_COMMAND = "gh repo clone Simple-With-Us/HogHunter /tmp/hh-verify"
DENY_MARKER = "hh-verify"
ALLOW_COMMAND = "git clone https://github.com/someone/else.git /tmp/else"
# The secret guard's probe: any `ps` is a hard deny (rule C of scripts/hooks/secret-guard-pretooluse.py), and its
# reason names the command in backticks.
SECRET_DENY_COMMAND = "ps aux"
SECRET_DENY_MARKER = "`ps`"
# Formats that are the plain-text exit-2 contract (the reason on stderr, exit code 2, nothing on stdout).
EXIT2_FORMATS = ("kimi",)

# Environment variables that would mask a broken install if they leaked into a probe.
_SCRUB_ENV = (
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONSTARTUP",
    "PYTHONSAFEPATH",
    "PYTHONUSERBASE",
    "PYTHONUTF8",
    "PYTHONDONTWRITEBYTECODE",
    "VIRTUAL_ENV",
    "FLEET_APPS_JSON",
    "FLEET_LAYOUT",
    "FLEET_LANES_ROOT",
    "FLEET_LANES_EXTERNAL_ROOT",
    "FLEET_LANE_GUARD",
    "AGENT_SEAT",
)

# The guard's own kill switch (guard.py: Owner-only note).  Imported from guard.py when that works, so the
# two cannot drift; these literals are the fallback for a guard.py that cannot be imported, which is exactly
# when `verify` must still run.  The tests assert they equal guard.py's.
_FALLBACK_ENV_GUARD = "FLEET_LANE_GUARD"
_FALLBACK_OFF_VALUES = frozenset({"off", "0", "false", "no", "disabled"})


def guard_switch() -> tuple[str, frozenset]:
    """(name of the guard's kill-switch environment variable, the values that mean off)."""
    try:
        from . import guard

        return guard.ENV_GUARD, frozenset(guard._OFF_VALUES)
    except Exception:
        return _FALLBACK_ENV_GUARD, _FALLBACK_OFF_VALUES


def _is_off(value: object) -> bool:
    """True when `value` (a string, or a JSON boolean or number) switches the guard off."""
    return str(value).strip().lower() in guard_switch()[1]


_OURS_RE = re.compile(
    r"(?:^|[\s/'\"=])(?:"
    + re.escape(HOOK_NAME)
    + "|"
    + re.escape(FLEET_HOOK_NAME)
    + "|"
    + re.escape(MINIMAX_HOOK_NAME)
    + r")(?=$|[\s'\"])"
)


_CLAUDE_FILE_RE = re.compile(
    r"(?:^|[\s/'\"=])" + re.escape(CLAUDE_FILE_HOOK_NAME) + r"(?=$|[\s'\"])"
)


class Refused(Exception):
    """A safe refusal.  Nothing was written."""


class ShapeError(Refused):
    """A config file is JSON but not shaped the way the platform's hook schema is."""


# --------------------------------------------------------------------------- paths and source


@dataclass(frozen=True)
class Paths:
    home: str
    stable: str
    apps: str | None = None
    xdg_config_home: str | None = (
        None  # the absolute XDG config root the environment names (ENV_XDG_CONFIG_HOME), else None
    )

    @property
    def apps_dir(self) -> str:
        """The apps folder:  the one named by FLEET_APPS_ROOT when it is set.

        A server host keeps the apps folder on a volume and links no ~/apps
        into the home, so the installer must write there and not create a
        second apps folder under the home.
        """
        return self.apps or os.path.join(self.home, "apps")

    @property
    def local_bin(self) -> str:
        """`<home>/.local/bin`:  on PATH for a login shell and for the units server_working_dirs.py writes, so it is where the
        git shim is linked.  Never created by this tool."""
        return os.path.join(self.home, *USER_BIN_REL)

    @property
    def lane_shim(self) -> str:
        return os.path.join(self.apps_dir, LANE_NAME)

    @property
    def hook_shim(self) -> str:
        return os.path.join(self.stable, HOOK_NAME)

    @property
    def fleet_shim(self) -> str:
        return os.path.join(self.stable, FLEET_HOOK_NAME)

    @property
    def claude_file_shim(self) -> str:
        return os.path.join(self.stable, CLAUDE_FILE_HOOK_NAME)

    @property
    def clutch_hooks(self) -> str:
        return os.path.join(self.stable, *CLUTCH_HOOKS_FILE.split("/"))

    @property
    def clutch_patch(self) -> str:
        return os.path.join(self.home, *CLUTCH_PATCH_REL.split("/"))

    @property
    def kimi_config(self) -> str:
        return os.path.join(self.home, *KIMI_CONFIG_REL.split("/"))

    @property
    def minimax_bundle(self) -> str:
        return os.path.join(self.home, *MINIMAX_PLUGIN_REL.split("/"))

    @property
    def minimax_manifest(self) -> str:
        return os.path.join(self.minimax_bundle, *MINIMAX_MANIFEST_FILE.split("/"))

    @property
    def minimax_hooks(self) -> str:
        return os.path.join(self.minimax_bundle, *MINIMAX_HOOKS_FILE.split("/"))

    @property
    def copilot_hooks(self) -> str:
        return os.path.join(self.home, *COPILOT_HOOKS_REL.split("/"))

    @property
    def opencode_config(self) -> str:
        return os.path.join(self.opencode_config_dir, "opencode.json")

    @property
    def opencode_config_dir(self) -> str:
        """The folder OpenCode reads `opencode.json` from, by OpenCode's own rule:  `<XDG config root>/opencode` when the
        environment names an absolute XDG root, else `~/.config/opencode`."""
        base = self.xdg_config_home or os.path.join(self.home, ".config")
        return os.path.join(base, "opencode")

    @property
    def git_shim(self) -> str:
        """The git shim in the stable dir, the target of the link below."""
        return os.path.join(self.stable, *GIT_SHIM_FILE.split("/"))

    @property
    def git_shim_link(self) -> str:
        """`<home>/.local/bin/git`, the link that puts the git shim on PATH (see USER_BIN_REL)."""
        return os.path.join(self.local_bin, GIT_SHIM_LINK_NAME)

    @property
    def opencode_plugin(self) -> str:
        return os.path.join(self.stable, *OPENCODE_PLUGIN_FILE.split("/"))

    @property
    def opencode_plugin_dir(self) -> str:
        return os.path.dirname(self.opencode_plugin)

    @property
    def package_dir(self) -> str:
        return os.path.join(self.stable, PACKAGE)

    @property
    def registry(self) -> str:
        return os.path.join(self.stable, REGISTRY_NAME)

    @property
    def version(self) -> str:
        return os.path.join(self.stable, VERSION_NAME)

    @property
    def muse_seat(self) -> str:
        return os.path.join(self.stable, MUSE_SEAT_NAME)

    @property
    def muse_bundle(self) -> str:
        return os.path.join(self.stable, *MUSE_PLUGIN_DIR.split("/"))

    @property
    def muse_manifest(self) -> str:
        return os.path.join(self.stable, *MUSE_MANIFEST.split("/"))

    @property
    def muse_wrapper(self) -> str:
        return os.path.join(self.stable, *MUSE_WRAPPER.split("/"))

    @property
    def zcode_seat_bin(self) -> str:
        return os.path.join(self.home, ZCODE_SEAT_BIN_DIRNAME)

    @property
    def zcode_bashrc(self) -> str:
        return os.path.join(self.home, ".bashrc")


def _apps_root(home: str, env: dict[str, str] | None = None) -> str:
    """The apps folder:  FLEET_APPS_ROOT when it is set, else <home>/apps.

    A server host keeps the apps folder on a volume and links no ~/apps into
    the home, so the installer must write there and not create a second apps
    folder under the home.  `~` expands against the home and a relative path
    is joined onto it, the way FLEET_LANES_ROOT is read.
    """
    env = os.environ if env is None else env
    raw = (env.get("FLEET_APPS_ROOT") or "").strip()
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return os.path.join(home, raw[2:])
    if raw and os.path.isabs(raw):
        return raw
    if raw:
        return os.path.join(home, raw)
    return os.path.join(home, "apps")


def _xdg_config_home(env: dict[str, str] | None = None) -> str | None:
    """The XDG config root the environment names, or None.

    OpenCode's own rule, so the installer reads the variable the same way:  an empty or unset value means `~/.config`
    (returned as None, and the caller joins the default onto the home).  A relative value is invalid by the XDG base
    directory specification and is ignored, because a config root that moved with the working directory is not a root.
    """
    env = os.environ if env is None else env
    raw = env.get(ENV_XDG_CONFIG_HOME) or ""
    if raw and os.path.isabs(raw):
        return os.path.normpath(raw)
    return None


def make_paths(home: str, stable_dir: str | None = None,
               env: dict[str, str] | None = None) -> Paths:
    """`home` is required: only the CLI supplies a default, so a test cannot reach the real home by
    leaving the argument out.

    `FLEET_APPS_ROOT` names the apps folder when it is not under the home, as on a server host
    that keeps it on a volume; the stable dir then lives inside it.

    `XDG_CONFIG_HOME` names the config root OpenCode reads, the way OpenCode itself reads it, so a
    session started with one set (a second engine with its own config tree) has its `opencode.json`
    merged and not the home's.
    """
    if not home:
        raise ValueError("home is required")
    h = os.path.abspath(home)
    apps = _apps_root(h, env)
    s = os.path.abspath(stable_dir) if stable_dir else os.path.join(apps, STABLE_DIRNAME)
    return Paths(home=h, stable=s, apps=apps, xdg_config_home=_xdg_config_home(env))


def host_paths(home: str, stable_dir: str | None = None,
               env: dict[str, str] | None = None) -> Paths:
    """The paths for a real install on this host.

    The apps folder is the one the host already keeps:  the copy under the home when it is
    there, and otherwise the volume the host names in FLEET_SERVER_VOLUME, where a server host
    keeps it and links no ~/apps into the home.  Without this an install on such a host would
    write a second apps folder under the home, the one the owner asked to be rid of.
    """
    env = dict(os.environ if env is None else env)
    env["FLEET_APPS_ROOT"] = _host_apps_root(home, env)
    return make_paths(home, stable_dir, env)


def server_volume(env: dict[str, str] | None = None) -> str | None:
    """The volume a host keeps its trees on, when the host names one.

    The path is read from the environment, so it is not in this repository.  A host
    that names no volume has none, and the copy under the home is the only fallback
    there is.
    """
    env = dict(os.environ if env is None else env)
    raw = (env.get(ENV_SERVER_VOLUME) or "").strip()
    if not raw:
        return None
    path = os.path.abspath(os.path.expanduser(raw))
    return path if os.path.isdir(path) else None


def _env_path(raw: str, home: str) -> str:
    """A configured root read the way layout.py reads one.

    "~" is the home, "~/x" is under it, an absolute path is itself, and a relative path is joined onto the
    home, so a setting selects the same directory here that `lane new` uses.
    """
    raw = (raw or "").strip()
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return os.path.join(home, raw[2:])
    if os.path.isabs(raw):
        return raw
    return os.path.join(home, raw)


def _real_path(path: str) -> str:
    """The path a directory really lives at, when it can be read.

    `os.path.realpath` resolves a symlink to its target and leaves a real
    directory alone.  A path that cannot be resolved is returned unchanged, so a
    missing or unreadable directory never turns into an empty string.
    """
    try:
        return os.path.realpath(path)
    except OSError:
        return path


def _host_apps_root(home: str, env: dict[str, str]) -> str:
    """The apps folder this host keeps, resolved through its real path.

    A configured root wins; then the copy under the home when it is there; then the
    volume the host names, which holds the real tree on a server host.  This is where the tools are
    WRITTEN, so a configured root wins even before the directory is there;  the roots they READ are
    resolved by _resolved_root, which counts a candidate only when the directory is.

    The chosen root is resolved through its real path, because the sanctioned server layout
    keeps the home's `apps` as a symlink into the volume.  Without that step the writer here
    spells the root as the path under the home while the mover, which names the volume,
    spells it as the path on the volume, and a writer and a checker then disagree about one
    directory and no apply can settle the row.  On a host whose `apps` is a real directory,
    `realpath` is a no-op and nothing changes.  See AFC-985.
    """
    configured = (env.get("FLEET_APPS_ROOT") or "").strip()
    if configured:
        return _real_path(_apps_root(home, env))
    local = os.path.join(home, "apps")
    if os.path.isdir(local):
        return _real_path(local)
    volume = server_volume(env)
    if volume is not None:
        canonical = os.path.join(volume, "apps")
        if os.path.isdir(canonical):
            return _real_path(canonical)
    return local


def host_code_root(home: str, env: dict[str, str] | None = None) -> str:
    """Where the integration trees live on this host:  FLEET_CODE_ROOT, then ~/Code, then the volume.

    A server host keeps the trees on the volume and gives the root account no ~/Code, so a guard that
    resolved only the home would not see them.  The rule is the one scripts/fleet_lanes/server_working_dirs.py
    uses and the one the generated hook shims run, so the registry this host installs names the same
    directories the guard looks at.
    """
    env = dict(os.environ if env is None else env)
    return _resolved_root(home, "Code", env)


def _guard_code_root(home: str, volume: str = "") -> str:
    """Where the guard will look for the integration trees, resolved the way the hook shim resolves them.

    The shim exports FLEET_CODE_ROOT before the guard's Python starts:  the environment first, then the
    home, then the volume it carries.  A probe's own environment holds no fleet root, so the volume the shim
    carries is the one that decides.  A probe that wrote under <home>/Code would test a path the guard does
    not watch on a server host, where the trees live on the volume and the root account has no ~/Code:  the
    guard would allow that write, the probe would read the allow as a failure to deny, and `apply tools`
    would refuse an install that is correct.
    """
    env = {ENV_SERVER_VOLUME: volume} if volume else {}
    return host_code_root(home, env)


def host_apps_root(home: str, env: dict[str, str] | None = None) -> str:
    """Where the apps folder lives on this host:  FLEET_APPS_ROOT, then ~/apps, then the volume."""
    env = dict(os.environ if env is None else env)
    return _resolved_root(home, "apps", env)


def _resolved_root(home: str, name: str, env: dict[str, str]) -> str:
    """The host's folder for `name`, resolved the way the host's own tools resolve it.

    The environment first, then the copy under the home when it is there, then the volume the host names in
    FLEET_SERVER_VOLUME, and a candidate counts only when the directory is there.  That is the rule
    scripts/fleet_lanes/server_working_dirs.py uses, so a stale setting cannot point the guard at a path that
    is not on this host.

    The apps root is resolved through its real path, so this reader and the writer in
    `_host_apps_root` cannot spell one directory two ways.  The sanctioned server layout keeps the
    home's `apps` as a symlink into the volume, and a checker that read the home spelling while the
    mover wrote the volume spelling is exactly the drift no apply could settle.  The code root is
    left alone:  `scripts/fleet_lanes/server_working_dirs.py` reads it without a resolution, and
    the two have to keep agreeing.  See AFC-985.
    """
    resolve = _real_path if name == "apps" else (lambda path: path)
    configured = (env.get(ROOT_ENV_VARS[name]) or "").strip()
    if configured:
        candidate = _env_path(configured, home)
        if os.path.isdir(candidate):
            return resolve(candidate)
    local = os.path.join(home, name)
    if os.path.isdir(local):
        return resolve(local)
    volume = server_volume(env)
    if volume is not None:
        canonical = os.path.join(volume, name)
        if os.path.isdir(canonical):
            return resolve(canonical)
    return local


@dataclass(frozen=True)
class Source:
    scripts_dir: str  # the directory that CONTAINS fleet_lanes/
    registry: str  # fleet-apps.json to copy
    sha: str  # git sha of the source checkout, or "unknown"


_SHA_RE = re.compile(r"^[0-9a-f]{7,64}$")


def git_head(path: str, timeout: float = 10.0) -> str:
    """HEAD of the checkout that holds `path`, read-only; "unknown" when git cannot say."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
    try:
        p = subprocess.run(
            ["git", "--no-optional-locks", "-C", path, "rev-parse", "HEAD"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            timeout=timeout,
        )
        sha = p.stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return sha if p.returncode == 0 and _SHA_RE.match(sha) else "unknown"


def resolve_source(
    scripts_dir: str | None = None,
    registry: str | None = None,
    sha: str | None = None,
    sha_fn: Callable[[str], str] = git_head,
) -> Source:
    """The tree to install from.  The defaults are the checkout this module runs from; `sha` is
    injectable (--sha, tests)."""
    sd = (
        os.path.abspath(scripts_dir)
        if scripts_dir
        else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    if registry:
        reg = os.path.abspath(registry)
    else:
        up = os.path.join(os.path.dirname(sd), REGISTRY_NAME)
        reg = up if os.path.isfile(up) else os.path.join(sd, REGISTRY_NAME)
    return Source(scripts_dir=sd, registry=reg, sha=sha if sha else sha_fn(sd))


# --------------------------------------------------------------------------- what the shell scripts mirror of the guard


@dataclass(frozen=True)
class GuardFacts:
    """The few facts about guard.py that the generated shell scripts mirror.  They are read once, when a script
    is generated, never when it runs.  Anything that cannot be mirrored exactly is left out and named in
    `problems`: a script then does LESS filtering (more calls reach the guard), never more."""

    words: tuple = ()  # guard._TRIGGER's literal words, lower case; () = no prefilter
    lookalikes: tuple = ()  # non-ASCII characters that re.IGNORECASE folds onto a letter of those words
    max_chars: int = 0  # guard.MAX_COMMAND_CHARS; 0 = unknown, so no size gate
    shell_hints: tuple = ()  # guard._SHELL_TOOL_HINTS plus "bash"; () = the Muse wrapper filters nothing
    problems: tuple = ()  # why something above is missing, for `plan`


_TRIGGER_WORDS_RE = re.compile(r"[a-z][a-z-]*(?:\|[a-z][a-z-]*)*")
_HINT_RE = re.compile(r"[a-z][a-z_]*")


@functools.lru_cache(maxsize=16)
def _fold_lookalikes(letters: str) -> tuple:
    """The non-ASCII characters that match one of `letters` under re.IGNORECASE.  Python folds U+212A (Kelvin
    sign) onto k and U+0130 and U+0131 onto i, so a payload can hold a trigger word without the ASCII spelling.
    Only the Basic Multilingual Plane is scanned (about 30 ms); the tests scan every code point and assert
    nothing above it folds onto an ASCII letter."""
    cls = re.compile("[" + letters + "]", re.IGNORECASE)
    return tuple(
        ch
        for ch in map(chr, range(0x80, 0x10000))
        if not 0xD800 <= ord(ch) < 0xE000 and cls.fullmatch(ch)
    )


def _facts_from_values(
    pattern: object, flags_ok: bool, max_chars: object, hints: object, where: str
) -> GuardFacts:
    problems: list = []
    words: tuple = ()
    look: tuple = ()
    if not isinstance(pattern, str) or not _TRIGGER_WORDS_RE.fullmatch(pattern):
        problems.append(
            f"{where}: guard._TRIGGER is not a plain alternation of lower-case literal words, so the "
            "hook shim has NO prefilter and starts Python on every call (still correct, only slower)"
        )
    elif not flags_ok:
        problems.append(
            f"{where}: guard._TRIGGER is not compiled with exactly re.IGNORECASE, so the hook shim has "
            "NO prefilter and starts Python on every call (still correct, only slower)"
        )
    else:
        words = tuple(pattern.split("|"))
        look = _fold_lookalikes("".join(sorted({c for w in words for c in w if c.isalpha()})))
    cap = (
        max_chars
        if isinstance(max_chars, int) and not isinstance(max_chars, bool) and max_chars > 0
        else 0
    )
    tools: tuple = ()
    if (
        isinstance(hints, (tuple, list))
        and hints
        and all(isinstance(h, str) and _HINT_RE.fullmatch(h) for h in hints)
    ):
        tools = tuple(dict.fromkeys(("bash",) + tuple(hints)))
    else:
        problems.append(
            f"{where}: guard._SHELL_TOOL_HINTS is not a tuple of plain lower-case words, so the Muse "
            "wrapper cannot tell shell tools from others and hands every tool call to the guard"
        )
    return GuardFacts(words, look, cap, tools, tuple(problems))


def _guard_facts_local() -> GuardFacts:
    """From the guard this module sits beside (the usual case: the checkout being installed)."""
    try:
        from . import guard as g

        trigger = g._TRIGGER
        return _facts_from_values(
            trigger.pattern,
            (trigger.flags & ~re.UNICODE) == re.IGNORECASE,
            getattr(g, "MAX_COMMAND_CHARS", None),
            getattr(g, "_SHELL_TOOL_HINTS", None),
            "guard.py",
        )
    except Exception as exc:  # an unreadable guard must not stop an install: it gets no filtering
        return GuardFacts(
            problems=(
                f"guard.py cannot be read for the shell scripts ({type(exc).__name__}: {exc}); "
                "they get no prefilter and no tool filter",
            )
        )


def _is_re_name(node: object, attr: str) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == attr
        and isinstance(node.value, ast.Name)
        and node.value.id == "re"
    )


def _const_int(node: object) -> object:
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, int)
        and not isinstance(node.value, bool)
    ):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mult, ast.Add)):
        left, right = _const_int(node.left), _const_int(node.right)
        if isinstance(left, int) and isinstance(right, int):
            return left * right if isinstance(node.op, ast.Mult) else left + right
    return None


def _guard_facts_from_file(path: str) -> GuardFacts:
    """From another tree's guard.py (a --source elsewhere, or the stable copy), WITHOUT running it: the three
    assignments are read from the syntax tree, and only the plain shapes guard.py uses are understood."""
    try:
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
    except (OSError, SyntaxError, ValueError) as exc:
        return GuardFacts(
            problems=(
                f"{path} cannot be read for the shell scripts ({type(exc).__name__}: {exc}); "
                "they get no prefilter and no tool filter",
            )
        )
    pattern: object = None
    flags_ok = False
    cap: object = None
    hints: object = None
    for node in tree.body:
        if not (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            continue
        name, value = node.targets[0].id, node.value
        if name == "_TRIGGER":
            if (
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Attribute)
                and value.func.attr == "compile"
                and isinstance(value.func.value, ast.Name)
                and value.func.value.id == "re"
                and len(value.args) == 2
                and not value.keywords
                and isinstance(value.args[0], ast.Constant)
                and isinstance(value.args[0].value, str)
            ):
                pattern, flags_ok = value.args[0].value, _is_re_name(value.args[1], "IGNORECASE")
        elif name == "MAX_COMMAND_CHARS":
            cap = _const_int(value)
        elif name == "_SHELL_TOOL_HINTS":
            if isinstance(value, ast.Tuple) and all(
                isinstance(e, ast.Constant) and isinstance(e.value, str) for e in value.elts
            ):
                hints = tuple(e.value for e in value.elts)
    return _facts_from_values(
        pattern, flags_ok, cap, hints, os.path.basename(os.path.dirname(path)) + "/guard.py"
    )


def read_guard_facts(scripts_dir: str | None = None) -> GuardFacts:
    """What the shell scripts mirror of the guard that is (or will be) installed from `scripts_dir`, a directory
    that contains fleet_lanes/.  None, or this very package, means the imported guard; any other tree is read as
    text (see `_guard_facts_from_file`)."""
    if scripts_dir is None:
        return _guard_facts_local()
    pkg = os.path.join(scripts_dir, PACKAGE)
    if os.path.realpath(pkg) == os.path.realpath(os.path.dirname(os.path.abspath(__file__))):
        return _guard_facts_local()
    return _guard_facts_from_file(os.path.join(pkg, "guard.py"))


# --------------------------------------------------------------------------- shims

_PY_BOOT = (
    "import sys, runpy; sys.path.insert(0, sys.argv.pop(1)); "
    'runpy.run_module("{module}", run_name="__main__", alter_sys=True)'
)

_JSON_U_ESCAPE = "*'\\u'*"  # shell: any payload holding a backslash and a u (a JSON \uXXXX escape)


def _ci_glob(word: str) -> str:
    """A shell case pattern that finds `word` in any ASCII letter case, using bracket pairs only.  It needs no
    external tool (a `tr` that is missing from a hook's PATH would read as "nothing found").  The scripts run it
    under LC_ALL=C (_C_LOCALE_LINES), so it compares bytes whatever locale the caller has."""
    return "*" + "".join(f"[{c}{c.upper()}]" if c.isalpha() else c for c in word) + "*"


# Both generated scripts match the raw payload BYTES, so they set LC_ALL=C before reading it.  In a multibyte locale
# such as ja_JP.SJIS or zh_CN.GB18030 an ASCII byte can be the second byte of a character, and bash and zsh (not
# dash) then read the last byte of a UTF-8 character and the next letter as one character: a trigger word glued to
# a non-ASCII character would never match.  The caller's value is put back, exactly as it was, before the guard runs.
_C_LOCALE_LINES = [
    "# Match bytes, not characters: in a multibyte locale an ASCII letter can be the second byte of a character.",
    "_lg_lc=${LC_ALL-}",
    "_lg_lcset=${LC_ALL+x}",
    "LC_ALL=C",
]
_RESTORE_LOCALE = 'if [ -n "$_lg_lcset" ]; then LC_ALL=$_lg_lc; else unset LC_ALL; fi'


@functools.lru_cache(maxsize=16)
def _lower_lookalikes(letters: str) -> tuple:
    """The non-ASCII characters whose str.lower() holds one of `letters`.  guard._extract lower()s the tool name
    before it looks for a shell word, and U+0130 lowers to i plus a combining dot (U+212A, the Kelvin sign, lowers to
    k), so such a character could complete a shell word without its ASCII spelling.  Basic Multilingual Plane only,
    like _fold_lookalikes; the tests scan every code point."""
    want = set(letters)
    return tuple(
        ch
        for ch in map(chr, range(0x80, 0x10000))
        if not 0xD800 <= ord(ch) < 0xE000 and want.intersection(ch.lower())
    )


def _shim_root_lines(volume: str | None) -> list:
    """The shell lines a generated hook shim uses to resolve the fleet roots.

    A hook process often inherits no profile:  a systemd unit, a tool that clears the environment, or a
    session started from a bare shell.  On a server host the integration trees and the apps folder live on a
    volume and the root account has no ~/Code and no ~/apps, so a guard that resolved only the home would not
    see the server's integration tree and would allow a clone into it.  The shim therefore resolves the roots
    itself, in the order scripts/fleet_lanes/server_working_dirs.py resolves them:  the environment, then the
    home directory, then the volume the host names in FLEET_SERVER_VOLUME.  A candidate counts only when the
    directory is there, so a stale setting cannot point the guard at a path that is not on this host.

    `volume` is the host's volume, baked in as the default for a process that inherits no environment at all.
    The volume's path is host configuration:  it is read from the environment when the shim is generated and
    never lives in this repository.
    """
    out = [
        "# The fleet roots:  the environment first, then the home directory, then the volume the host names",
        "# in FLEET_SERVER_VOLUME, and a candidate counts only when the directory is there.  A hook",
        "# process often inherits no profile, so the shim resolves the roots itself:  on a server host",
        "# the root account has no ~/Code and no ~/apps, and a guard that looked only there would not",
        "# see the integration tree and would allow a clone into it.",
        "_lg_home=${HOME:-}",
        "_lg_vol=${FLEET_SERVER_VOLUME:-}",
    ]
    if volume:
        out.append(f'if [ -z "$_lg_vol" ]; then _lg_vol={shlex.quote(volume)}; fi')
    out += [
        "_lg_vol_code=",
        "_lg_vol_apps=",
        "_lg_vol_lanes=",
        'if [ -n "$_lg_vol" ]; then',
        "  _lg_vol_code=$_lg_vol/Code",
        "  _lg_vol_apps=$_lg_vol/apps",
        "  _lg_vol_lanes=$_lg_vol/apps/lanes",
        "fi",
        "_lg_root() {",
        "  # $1 = the configured value;  the rest are the fallbacks, tried in order.  A candidate counts",
        "  # only when the directory is there, the rule server_working_dirs.py uses, and a configured root",
        "  # is read the way layout.py reads one:  a lone tilde is the home, a tilde and a slash are",
        "  # under it, an absolute path is itself, and a relative path is joined onto the home.",
        "  # With no home at all there is nothing to join onto, so the path stays as it is, which is what",
        "  # os.path.join(home, raw) reads it as.",
        "  _lg_c=",
        '  if [ -n "$1" ]; then',
        '    if [ "$1" = "~" ]; then',
        "      _lg_c=$_lg_home",
        '    elif [ "${1%%/*}" = "~" ]; then',
        '      if [ -z "$_lg_home" ]; then _lg_c=${1#??}; else _lg_c=$_lg_home/${1#??}; fi',
        '    elif [ "${1#/}" != "$1" ]; then',
        "      _lg_c=$1",
        "    else",
        '      if [ -z "$_lg_home" ]; then _lg_c=$1; else _lg_c=$_lg_home/$1; fi',
        "    fi",
        "  fi",
        '  if [ -n "$_lg_c" ] && [ -d "$_lg_c" ]; then',
        "    printf '%s' \"$_lg_c\"",
        "    return 0",
        "  fi",
        "  shift",
        '  for _lg_d in "$@"; do',
        '    if [ -n "$_lg_d" ] && [ -d "$_lg_d" ]; then',
        "      printf '%s' \"$_lg_d\"",
        "      return 0",
        "    fi",
        "  done",
        "  return 1",
        "}",
    ]
    return out


def _shim_resolve_lines() -> list:
    """The lines inside the shim's _lg_py that resolve the roots and export them.

    The guard reads the roots from the environment (layout.make_roots), so the three variables are exported
    before Python starts.  A root that resolves nowhere is not exported at all:  the environment stays as it
    was, and layout falls back to the home the way it always did.
    """
    # server_working_dirs.py resolves the lanes root from FLEET_LANES_ROOT, the home and the volume, and
    # never from the apps root, so the shim must not offer a candidate the host tools do not:  a custom
    # FLEET_APPS_ROOT would otherwise point the guard at a different directory than the host tools read.
    lanes = (
        '  _lg_lanes=$(_lg_root "${FLEET_LANES_ROOT:-}" "$_lg_home/apps/lanes"'
        ' "$_lg_vol_lanes") || _lg_lanes='
    )
    return [
        "  # the fleet roots, resolved the way server_working_dirs.py resolves them",
        '  _lg_code=$(_lg_root "${FLEET_CODE_ROOT:-}" "$_lg_home/Code" "$_lg_vol_code") || _lg_code=',
        '  _lg_apps=$(_lg_root "${FLEET_APPS_ROOT:-}" "$_lg_home/apps" "$_lg_vol_apps") || _lg_apps=',
        lanes,
        '  if [ -n "$_lg_code" ]; then export FLEET_CODE_ROOT="$_lg_code"; fi',
        '  if [ -n "$_lg_apps" ]; then export FLEET_APPS_ROOT="$_lg_apps"; fi',
        '  if [ -n "$_lg_lanes" ]; then export FLEET_LANES_ROOT="$_lg_lanes"; fi',
    ]


def render_hook_shim(
    facts: GuardFacts | None = None,
    *,
    module: str | None = None,
    purpose: Sequence[str] | None = None,
    extra_words: Sequence[str] = (),
    extra_globs: Sequence[str] = (),
    volume: str | None = None,
) -> str:
    """lane-guard-hook.  Relocatable: it derives its directory from $0, so a staged copy runs itself.
    `module` and `purpose` make the same script for another hook module (fleet-guard-hook); with empty
    GuardFacts there is no prefilter.

    The prefilter.  The guard reads a command only when it holds one of a few words (guard._TRIGGER); a payload
    without any of them is allowed without being parsed.  Starting Python costs about 0.2 s on a loaded machine
    and this hook runs on every Bash call on five platforms, so the shell makes the same call first.  The match
    is on the RAW payload BYTES (LC_ALL=C while it runs, the caller's LC_ALL back before Python) and is a superset
    of the guard's: every word in any ASCII letter case, a JSON \\u escape (it can spell any letter), and the few
    non-ASCII letters that re.IGNORECASE folds onto them.  A payload over the guard's own size cap skips the match.
    Whatever is not provably free of a trigger goes to Python as the original bytes, and the guard decides exactly
    as it would have without the shell.

    `extra_words` (matched in any ASCII letter case) and `extra_globs` (case patterns, used as given) widen the match
    for a hook that runs a second guard (fleet-guard-hook adds the secret guard's).  They change nothing when the
    lane guard's own words are unknown: `facts.words` empty means no prefilter at all.

    `volume` is the volume a host keeps its trees on, baked into the shim as the default for a hook process that
    inherits no environment at all.  None reads it from the host's environment (the volume's path is host
    configuration and never lives in this repository);  an empty string means the host has no volume."""
    facts = read_guard_facts() if facts is None else facts
    boot = _PY_BOOT.format(module=module or f"{PACKAGE}.lane_guard_hook")
    volume = server_volume() if volume is None else (volume or None)
    out = [
        "#!/bin/sh",
        f"# {GENERATED_MARK}.  Do not edit; run `python3 -m fleet_lanes.install_tools apply tools`.",
    ] + list(
        purpose
        or (
            "# Runs the temp-checkout guard from THIS directory's copy of fleet_lanes, never from the caller's",
            "# working directory (-I).  The guard allows on any internal error, so `install_tools verify`",
            "# is the proof that it denies.  Arguments (--format FMT) pass through.",
        )
    )
    if facts.words:
        out += [
            "# Prefilter: a payload with none of the guard's trigger words (copied from guard.py when this file was",
            "# generated) cannot be denied, so it exits 0 here without starting Python.  The match is on the raw",
            "# payload, in any letter case, and also passes a JSON \\u escape and the non-ASCII letters that fold",
            "# onto a trigger letter.  Everything else reaches Python as the original bytes.",
        ]
    out += _shim_root_lines(volume)
    out += [
        "_lg_py() {",
        "  # the caller's LC_ALL, exactly as it was (set, empty or unset), for Python",
        '  if [ -n "${_lg_lcset-}" ]; then LC_ALL=$_lg_lc; else unset LC_ALL; fi',
        "  unset _lg_in _lg_lc _lg_lcset",
        '  case "$0" in',
        "    */*) D=${0%/*} ;;",
        "    *) D=. ;;",
        "  esac",
        '  D=$(cd "$D" && pwd -P) || exit 70',
        "  PYTHONPATH=$D",
        "  FLEET_APPS_JSON=$D/fleet-apps.json",
        "  export PYTHONPATH FLEET_APPS_JSON",
    ] + _shim_resolve_lines() + [
        f'  exec /usr/bin/env python3 -I -c \'{boot}\' "$D" "$@"',
        "}",
    ] + _C_LOCALE_LINES
    if not facts.words:
        out.append('_lg_py "$@"')
        return "\n".join(out) + "\n"
    out += ["if _lg_in=$(cat && printf x); then", "  _lg_in=${_lg_in%x}"]
    indent = "  "
    if facts.max_chars:
        out.append(f'  if [ "${{#_lg_in}}" -le {facts.max_chars} ]; then')
        indent = "    "
    out.append(f"{indent}case $_lg_in in")
    for word in tuple(facts.words) + tuple(w for w in extra_words if w not in facts.words):
        out.append(f"{indent}  {_ci_glob(word)}) ;;")
    for glob in extra_globs:
        out.append(f"{indent}  {glob}) ;;")
    out.append(f"{indent}  {_JSON_U_ESCAPE}) ;;")
    for ch in facts.lookalikes:
        out.append(f"{indent}  *{ch}*) ;;")
    out += [
        f"{indent}  *)",
        f"{indent}    # Antigravity fails closed on hook output without an explicit decision: a bare",
        f"{indent}    # {{}} reads as a deny with an empty reason, so its prefilter allow is explicit.",
        f"{indent}    case \" $* \" in",
        f"{indent}      *antigravity*) printf '%s\\n' '{{\"decision\":\"allow\"}}' ;;",
        f"{indent}    esac",
        f"{indent}    exit 0 ;;",
        f"{indent}esac",
    ]
    if facts.max_chars:
        out.append("  fi")
    out += ['  printf \'%s\' "$_lg_in" | _lg_py "$@"', "else", '  _lg_py "$@"', "fi"]
    return "\n".join(out) + "\n"


FLEET_SHIM_PURPOSE = (
    "# Runs the lane guard and then the secret guard from THIS directory's copy of fleet_lanes, never from the",
    "# caller's working directory (-I).  The first deny wins.  Both allow on any internal error, so `install_tools",
    "# verify` is the proof that it denies.  The prefilter below is the lane guard's trigger words plus the words",
    "# without which no secret-guard rule can fire.",
    "# Arguments (--format FMT, --exit2) pass through.",
)

# The words without which no rule of the secret guard (scripts/hooks/secret-guard-pretooluse.py) can fire, so a shell
# call with none of them (and no `ps` followed by white space, and no JSON \u escape) cannot be denied by it.  Matched
# in any ASCII letter case, which is a superset of the guard's case-sensitive patterns.  Rule A (a dump of a secret
# file) and rule D (stderr merged into one) need a secret path:  .secrets, credentials, client_info, .env, id_rsa,
# .pem, .p12, .key.  Rule B needs Bearer or Authorization.  Rule C2 needs pgrep.  Rule E needs a variable whose name
# holds KEY, TOKEN, SECRET, PASSWORD, PASSWD, DSN (APIKEY and API_KEY hold KEY).  Rule C is `ps` followed by white space:
# SECRET_PS_GLOBS.  The tests check these against the guard's own tables and run every rule through the shim.
SECRET_WORDS = (
    "bearer",
    "authorization",
    "pgrep",
    ".secrets",
    "credentials",
    "client_info",
    ".env",
    "id_rsa",
    ".pem",
    ".p12",
    "key",
    "token",
    "secret",
    "passw",
    "dsn",
)


def _secret_ps_globs() -> tuple:
    """`ps` followed by white space, as Python's \\s reads it:  an ASCII space, a backslash (a JSON \\t, \\n, \\r, \\f or
    \\v escape; a \\u escape is caught by the general rule), or a non-ASCII white-space character."""
    space = re.compile(r"\s")
    wide = [
        chr(c) for c in range(0x80, 0x10000) if not 0xD800 <= c < 0xE000 and space.fullmatch(chr(c))
    ]
    return ("*[pP][sS]' '*", "*[pP][sS]'\\'*") + tuple(f"*[pP][sS]{ch}*" for ch in wide)


SECRET_PS_GLOBS = _secret_ps_globs()


def render_fleet_hook_shim(facts: GuardFacts | None = None, *, volume: str | None = None) -> str:
    """fleet-guard-hook: the same script as lane-guard-hook, for fleet_lanes.fleet_guard_hook.  Its prefilter is the
    lane guard's (`facts`, read from the guard) widened by the secret guard's words (SECRET_WORDS, SECRET_PS_GLOBS)
    and by Muse's file tool words, so an ordinary shell call exits 0 in `sh` without starting Python, and every
    call any guard could deny reaches it.  The file words widen every platform's copy alike;  only a
    `--format muse` run judges them (fleet_guard_hook), so the cost elsewhere is a Python start, never a
    different answer.  With no lane facts there is no prefilter at all.  `volume` is the host's volume,
    baked into the shim as the default for a hook process that inherits no environment (see render_hook_shim)."""
    facts = read_guard_facts() if facts is None else facts
    return render_hook_shim(
        GuardFacts(facts.words, facts.lookalikes, facts.max_chars, (), facts.problems),
        module=f"{PACKAGE}.fleet_guard_hook",
        purpose=FLEET_SHIM_PURPOSE,
        extra_words=SECRET_WORDS + MUSE_FILE_TOOL_WORDS,
        extra_globs=SECRET_PS_GLOBS,
        volume=volume,
    )


def render_clutch_hooks(stable: str) -> str:
    """The fleet-only hooks.json Clutch's @deepseek-ai/dsh-hooks-claude-code bridge reads.  The matcher is the engine's
    shell tool, `bash`; the command is the fleet hook in the Claude contract (hookSpecificOutput deny), which the
    bridge maps to a model-visible refusal.  Absolute paths only."""
    doc = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "bash",
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{shlex.quote(os.path.join(stable, FLEET_HOOK_NAME))} --format claude",
                            "timeout": HOOK_TIMEOUT_S,
                        }
                    ],
                }
            ]
        }
    }
    return json.dumps(doc, indent=2) + "\n"


def render_lane_shim(stable: str) -> str:
    boot = _PY_BOOT.format(module=f"{PACKAGE}.{LANE_NAME}")
    return (
        "#!/bin/sh\n"
        f"# {GENERATED_MARK}.  Do not edit; run `python3 -m fleet_lanes.install_tools apply tools`.\n"
        "# Same as `python3 -m fleet_lanes.lane`, but from the stable copy and not from the working directory.\n"
        f"D={shlex.quote(stable)}\n"
        "PYTHONPATH=$D\n"
        "FLEET_APPS_JSON=$D/fleet-apps.json\n"
        "export PYTHONPATH FLEET_APPS_JSON\n"
        f'exec /usr/bin/env python3 -I -c \'{boot}\' "$D" "$@"\n'
    )


# --------------------------------------------------------------------------- Muse Code: plugin bundle and seat shim


def render_muse_manifest(stable: str) -> str:
    """.muse-plugin/plugin.json.  Muse rejects a `matcher` on a plugin hook, so there is none; the command is an
    argv array with absolute paths only, because Muse runs hooks outside its sandbox with a cleared environment
    (and `muse plugins install` copies the bundle into its own cache, where a relative path would not find the
    stable dir).  Shape taken from a bundle that `muse plugins validate` accepted."""
    doc = {
        "schemaVersion": 1,
        "name": MUSE_PLUGIN_ID,
        "displayName": "Fleet Guards",
        "version": "1.2.0",
        "description": "Denies fleet-repo checkouts in temp directories (the Lane Map temp guard), the commands the "
        "secret guard blocks (ps, dumps of secret files), and file-tool reads and writes the fleet file guard "
        "refuses (secret paths, writes in the human integration tree or another seat's lane).",
        "compat": {"source": "native", "manifestDir": ".muse-plugin"},
        "capabilities": {
            "skills": [],
            "commands": [],
            "hooks": [
                {
                    "id": "lane-guard",
                    "event": "PreToolUse",
                    "command": ["/bin/sh", os.path.join(stable, *MUSE_WRAPPER.split("/"))],
                    "timeoutMs": MUSE_HOOK_TIMEOUT_MS,
                    "statusMessage": "Checking fleet guards",
                }
            ],
            "mcpServers": [],
            "reminders": [],
        },
    }
    return json.dumps(doc, indent=2) + "\n"


def muse_hook_argv(stable: str) -> list:
    """The hook command Muse is told to run (what the manifest holds)."""
    return ["/bin/sh", os.path.join(stable, *MUSE_WRAPPER.split("/"))]


MUSE_KEY_WINDOW = (
    4096  # the Muse wrapper reads a tool key only when it starts in the payload's first 4096 bytes
)


def _muse_key_function(key: str, facts: GuardFacts, absent: str | None) -> list:
    """Shell function _lg_plain_<key>: status 0 only when the payload is PROVABLY a call that guard._extract does
    not treat as a shell call -- and that the Muse file guard does not treat as a file call -- because of this
    key.  `absent`: a key that must not occur at all (the guard reads
    toolName only when there is no top-level tool_name).  The proof, all on raw bytes:

      * the key occurs exactly once, so there is no duplicate whose value Python's json would keep instead;
      * right after it comes `:"` or `: "`, so its value is a string (a null, a number, an object, or odd spacing
        around the colon is passed on);
      * no shell word and no Muse file tool word (MUSE_FILE_TOOL_WORDS), in any ASCII letter case, and no
        non-ASCII letter that lower() turns into a letter of one, appears anywhere after it (a superset of
        "in its value", so a namespaced `muse.write_file` is passed on too);
      * it starts in the first MUSE_KEY_WINDOW bytes, and between the first `{` and it there is no `{`, `}`, `[`,
        `]` or backslash.  Then no string before it can hide a quote, nothing is nested, and it is a key of the
        top-level object (in valid JSON the first `{` opens the top-level object; if the top level is not an
        object the guard does not see a shell call either, and the guard allows input that is not JSON at all).

    Only `case` globs scan the whole payload, because they stay linear in every shell.  The one expansion that
    looks for the key (`%%`) runs only when the window test passed, since bash takes seconds to run it to a key
    far into a 256 KB payload."""
    k = f"'\"{key}\"'"
    out = [f"_lg_plain_{key}() {{"]
    if absent:
        out.append(f"  case $_lg_in in *'\"{absent}\"'*) return 1 ;; esac")
    out += [
        "  case $_lg_in in",
        f"    *{k}*{k}*) return 1 ;;",
        f"    *{k}':\"'*|*{k}': \"'*) ;;",
        "    *) return 1 ;;",
        "  esac",
        "  case $_lg_in in",
        f"    $_lg_far*{k}*) return 1 ;;",
    ]
    for hint in tuple(facts.shell_hints) + MUSE_FILE_TOOL_WORDS:
        out.append(f"    *{k}{_ci_glob(hint)}) return 1 ;;")
    for ch in _lower_lookalikes(
        "".join(
            sorted(
                {
                    c
                    for h in tuple(facts.shell_hints) + MUSE_FILE_TOOL_WORDS
                    for c in h
                    if c.isalpha()
                }
            )
        )
    ):
        out.append(f"    *{k}*{ch}*) return 1 ;;")
    out += [
        "  esac",
        f"  _lg_t=${{_lg_in%%{k}*}}",
        "  case $_lg_t in *'{'*) ;; *) return 1 ;; esac",
        "  case ${_lg_t#*'{'} in *'{'*|*'}'*|*'['*|*']'*|*'\\'*) return 1 ;; esac",
        "  return 0",
        "}",
    ]
    return out


def render_muse_wrapper(stable: str, facts: GuardFacts | None = None) -> str:
    """hooks/lane-guard.sh.  A Muse plugin hook cannot carry a matcher, so Muse runs this on EVERY tool call.  It
    reads the payload and exits 0 at once only when it can PROVE from the raw bytes that guard._extract will not
    treat it as a shell call and the Muse file guard will not treat it as a file call: the top-level tool key
    the guards read (tool_name, or toolName when there is no tool_name) holds a plain string with none of the
    shell tool words and none of Muse's file tool words in it (see _muse_key_function).
    Everything else, a missing or null tool key, a key that only occurs nested or as a value, duplicate keys, odd
    spacing, a JSON \\u escape, goes to the stable fleet-guard-hook with --format muse as the original bytes (the
    Claude deny shape; an allow is empty stdout and exit 0), so the guards decide exactly as they would without the
    wrapper.  The match is on bytes under LC_ALL=C, and the guard gets the caller's LC_ALL back."""
    facts = read_guard_facts() if facts is None else facts
    out = [
        "#!/bin/sh",
        f"# {GENERATED_MARK}.  Do not edit; run `python3 -m fleet_lanes.install_tools apply tools`.",
        "# Muse Code plugin hook for the fleet guards (the temp-checkout guard, the secret guard and the Muse",
        "# file guard, in fleet-guard-hook).  Muse refuses a matcher on a plugin hook, so this runs",
        "# on EVERY tool call and must be cheap: a call that is provably neither a shell call nor a Muse file",
        "# call exits 0 here, before Python.",
        "# Muse starts hooks outside its sandbox with a cleared environment, so the path below is absolute and nothing",
        "# here relies on PATH or HOME.  Like every hook of this guard it allows when anything is wrong (exit 0,",
        "# no output); `install_tools verify muse` is the proof that it denies.",
        f"_lg_guard={shlex.quote(os.path.join(stable, FLEET_HOOK_NAME))}",
    ] + _C_LOCALE_LINES
    if facts.shell_hints:
        window, doublings = 16, 0
        while window < MUSE_KEY_WINDOW:
            window, doublings = window * 2, doublings + 1
        out += [
            "# Exit 0 early only when the tool key the guards read is provably a plain string with no shell word",
            "# and no Muse file tool word in it:",
            "# exactly once, a string value, nothing nested or escaped before it, in the first "
            f"{MUSE_KEY_WINDOW} bytes.  Anything",
            "# else (no key, null, nested, duplicated, odd spacing) is the guard's to decide.",
            "_lg_far=" + "?" * 16,
            f"for _lg_i in {' '.join(str(i) for i in range(1, doublings + 1))}; do _lg_far=$_lg_far$_lg_far; done",
        ]
        out += _muse_key_function("tool_name", facts, None)
        out += _muse_key_function("toolName", facts, "tool_name")
    out += [
        "if _lg_in=$(cat && printf x); then",
        "  _lg_in=${_lg_in%x}",
    ]
    if facts.shell_hints:
        out += [
            "  case $_lg_in in",
            f"    {_JSON_U_ESCAPE}) ;;",
            "    *) if _lg_plain_tool_name || _lg_plain_toolName; then exit 0; fi ;;",
            "  esac",
        ]
    out += [
        f"  {_RESTORE_LOCALE}",
        '  [ -x "$_lg_guard" ] || exit 0',
        '  printf \'%s\' "$_lg_in" | "$_lg_guard" --format muse',
        "else",
        f"  {_RESTORE_LOCALE}",
        '  [ -x "$_lg_guard" ] && "$_lg_guard" --format muse',
        "fi",
        "exit 0",
    ]
    return "\n".join(out) + "\n"


MUSE_SEAT_ACTIVE = (
    "_MUSE_SEAT_ACTIVE"  # exported by muse-seat; set means "muse-seat already ran in this chain"
)


def render_muse_seat() -> str:
    """muse-seat: start Muse Code as seat MC.  Sets AGENT_SEAT and AGENT_TAG, then execs the real `muse` that
    `command -v muse` finds.  It refuses (exit 127) when there is none, when the one it finds is this very script (a
    symlink named muse earlier on PATH, caught by -ef), and when it already ran in this chain of processes: a
    wrapper SCRIPT named muse that starts muse-seat again is a different file, so -ef cannot see it, and without the
    exported _MUSE_SEAT_ACTIVE it would exec itself forever.  The cost of that guard: inside a session muse-seat
    started, muse-seat refuses to start again; AGENT_SEAT is already MC there, so `muse` itself is the way."""
    return (
        "#!/bin/sh\n"
        f"# {GENERATED_MARK}.  Do not edit; run `python3 -m fleet_lanes.install_tools apply tools`.\n"
        f"# Starts Muse Code as the {MUSE_SEAT_TAG} seat: sets AGENT_SEAT and AGENT_TAG, then runs the real `muse`.\n"
        "# Arguments pass through.  The seat is set here, never guessed from a folder or a branch.\n"
        f'if [ -n "${{{MUSE_SEAT_ACTIVE}-}}" ]; then\n'
        "  echo 'muse-seat: muse-seat is already running in this chain of processes.  Either the muse found on PATH "
        "is a script that starts muse-seat again (put the real muse first in PATH), or this is a session muse-seat "
        f"started, where AGENT_SEAT is already {MUSE_SEAT_TAG}: run muse itself.' >&2\n"
        "  exit 127\n"
        "fi\n"
        f"{MUSE_SEAT_ACTIVE}=1\n"
        f"export {MUSE_SEAT_ACTIVE}\n"
        f"AGENT_SEAT={MUSE_SEAT_TAG}\n"
        f"AGENT_TAG={MUSE_SEAT_TAG}\n"
        "export AGENT_SEAT AGENT_TAG\n"
        "case $0 in\n"
        "  */*) _ms_self=$0 ;;\n"
        '  *) _ms_self=$(command -v "$0") || _ms_self=$0 ;;\n'
        "esac\n"
        "_ms_real=$(command -v muse) || _ms_real=\n"
        'if [ -z "$_ms_real" ] || [ ! -f "$_ms_real" ] || [ ! -x "$_ms_real" ]; then\n'
        "  echo 'muse-seat: cannot find the real muse on PATH; install Muse Code or add it to PATH.' >&2\n"
        "  exit 127\n"
        "fi\n"
        'if [ "$_ms_real" -ef "$_ms_self" ]; then\n'
        "  printf 'muse-seat: the muse found on PATH (%s) is this wrapper itself; put the real muse first "
        'in PATH, or call it by its full path.\\n\' "$_ms_real" >&2\n'
        "  exit 127\n"
        "fi\n"
        'exec "$_ms_real" "$@"\n'
    )


def render_zcode_seat_shim(tool: str, target: str) -> str:
    """One shim of ~/.fleet-zcode-seat-bin.  The seat is a default, never an override:  it is set only
    when every seat variable is unset (AGENT_SEAT, AGENT_LAUNCH_SEAT, AGENT_TAG) and the process is a
    Z Code session shell (ZCODE_SESSION_ID or ZCODE_RUNTIME_ENV is non-empty), which is how a launcher
    assignment, an existing seat and every non-Z-Code process keep the seat they already have.  The
    exec target is the ABSOLUTE path the apply resolved for the real tool, never a name for PATH to
    find again:  a shim that re-entered PATH lookup could find itself (the shim dir is PATH-fronted)
    and recurse.  `target` is quoted, so a tool installed under a path with spaces in it still runs.
    AGENT_LAUNCH_SEAT and AGENT_LAUNCHER are never written here or anywhere else in this feature."""
    return (
        "#!/bin/sh\n"
        f"# {GENERATED_MARK}.  Do not edit; run `python3 -m fleet_lanes.install_tools apply zcode`.\n"
        f"# Fleet seat shim for {tool}, one of {len(ZCODE_SEAT_TOOLS)} in a directory that sits at the front of PATH\n"
        "# through the marked block install_tools writes into ~/.bashrc.  A default, never an override:  it sets\n"
        f"# AGENT_SEAT={ZCODE_SEAT_TAG} only when every seat variable is unset (AGENT_SEAT, AGENT_LAUNCH_SEAT, AGENT_TAG)\n"
        "# and the process is a Z Code session shell (ZCODE_SESSION_ID or ZCODE_RUNTIME_ENV is non-empty);  a\n"
        "# launcher assignment, an existing seat and a process outside Z Code pass through with no seat touched,\n"
        "# and this file never writes AGENT_LAUNCH_SEAT or AGENT_LAUNCHER.  Then it execs the real tool.\n"
        'if [ -z "${AGENT_SEAT:-}" ] && [ -z "${AGENT_LAUNCH_SEAT:-}" ] && [ -z "${AGENT_TAG:-}" ] \\\n'
        '   && [ -n "${ZCODE_SESSION_ID:-}${ZCODE_RUNTIME_ENV:-}" ]; then\n'
        f"  AGENT_SEAT={ZCODE_SEAT_TAG}\n"
        "  export AGENT_SEAT\n"
        "fi\n"
        f"exec {shlex.quote(target)} \"$@\"\n"
    )


def render_zcode_bashrc_block() -> str:
    """The marked block `apply zcode` keeps in ~/.bashrc:  the shim dir at the front of PATH, then the
    same guarded seat default the shims carry, for the interactive shells the CLI's snapshot PATH does
    not reach.  The PATH handling is dedupe-then-force-prepend in pure POSIX sh:  every occurrence of
    the shim dir already in PATH is removed and the dir is put at the front unconditionally, so a
    snapshot bake (or an earlier source of this file followed by a later dotfile prepend) that left the
    dir behind another entry holding a fleet tool cannot shadow the shims, and re-sourcing the file
    never grows PATH or stacks a second copy.  The block carries GENERATED_MARK in both markers so a
    re-apply replaces it in place instead of stacking a second copy.  The prepend exports PATH and
    nothing else, and the only other export in the block is the guarded AGENT_SEAT default."""
    return (
        f"# --- begin {ZCODE_SEAT_BLOCK_NAME} --- {GENERATED_MARK}.  Do not edit; run "
        "`python3 -m fleet_lanes.install_tools apply zcode`.\n"
        "# Z Code Bash-tool shells take PATH and shell functions from the CLI's snapshot of this file but no\n"
        "# plain env exports, so the Z Code seat declaration travels two ways:  the shim directory at the front\n"
        f"# of PATH (each shim sets AGENT_SEAT={ZCODE_SEAT_TAG} for a Z Code shell that has no seat) and the guarded\n"
        "# export below for interactive shells.  A launcher assignment (AGENT_LAUNCH_SEAT), an existing\n"
        "# AGENT_SEAT or a chat tag (AGENT_TAG) always wins;  this block never writes AGENT_LAUNCH_SEAT or\n"
        "# AGENT_LAUNCHER.\n"
        '_zc_seat_bin="$HOME/' + ZCODE_SEAT_BIN_DIRNAME + '"\n'
        "# Drop every occurrence of the shim dir already in PATH, then put it at the front\n"
        "# unconditionally:  a prepend that runs later in the dotfiles must not leave the dir\n"
        "# behind another entry that also holds a fleet tool, and re-sourcing must never stack\n"
        "# a second copy.  Empty elements are dropped too:  a trailing or doubled colon leaves an\n"
        "# empty PATH element, and an empty element means the current directory, which turns a\n"
        "# shell's executable lookup into a search of wherever the shell happens to be.  The other\n"
        "# entries keep their order, duplicates included.\n"
        '_zc_old="${PATH:-}:"\n'
        '_zc_kept=""\n'
        '_zc_sep=""\n'
        'while [ -n "$_zc_old" ]; do\n'
        '  _zc_one="${_zc_old%%:*}"\n'
        '  _zc_old="${_zc_old#*:}"\n'
        '  if [ -n "$_zc_one" ] && [ "$_zc_one" != "$_zc_seat_bin" ]; then\n'
        '    _zc_kept="$_zc_kept$_zc_sep$_zc_one"\n'
        '    _zc_sep=":"\n'
        "  fi\n"
        "done\n"
        'export PATH="$_zc_seat_bin${_zc_kept:+:$_zc_kept}"\n'
        'unset _zc_seat_bin _zc_old _zc_kept _zc_sep _zc_one\n'
        'if [ -n "${ZCODE_SESSION_ID:-}" ] || [ -n "${ZCODE_RUNTIME_ENV:-}" ]; then\n'
        '  if [ -z "${AGENT_SEAT:-}" ] && [ -z "${AGENT_LAUNCH_SEAT:-}" ] && [ -z "${AGENT_TAG:-}" ]; then\n'
        f"    export AGENT_SEAT={ZCODE_SEAT_TAG}\n"
        "  fi\n"
        "fi\n"
        f"# --- end {ZCODE_SEAT_BLOCK_NAME} --- {GENERATED_MARK}.\n"
    )


def render_opencode_plugin() -> str:
    """opencode-plugin/index.ts in the stable dir, loaded as a directory by OpenCode V2.  V2 has no config
    hooks key and its plugin entries must name a DIRECTORY; the directory's index.ts is the module.  The plugin
    has two halves.  The guard registers tool execute.before (keyed on the presence of a command in the tool
    args, because OpenCode's shell tool name is not confirmed) and throws on a guard denial, which OpenCode
    surfaces to the model and turns into a tool error without running the call.  A guard that cannot answer is
    a denial.  It runs the stable fleet-guard-hook with a Claude-shaped payload and reads the Claude deny shape
    back; the guard prints NOTHING on allow, so empty output is an allow (parsing it as JSON turned every
    allowed call into a denial).  An older lane mover watches the session events to move a session that OpenCode
    created inside its own worktree root into the seat's fleet lane for that repo, once, shortly after the
    session starts.  It reads session fields at the paths of an earlier build, so it never moves anything,
    and it is left unfixed on purpose:  the worktree strategy below places those worktrees in lanes instead.
    Had it worked, the repo would come from the worktree's origin remote, the slug comes from the session title
    (the session's own OpenCode slug as fallback), the lane is created or reused through the seat's lane tool
    with AGENT_SEAT=OPENCODE (`lane new` refuses nothing and is idempotent for an existing lane), and the move
    itself is the same session.move call the session_move tool performs.  Lane creation is bounded to two children
    at once and one creation per repo/slug key, the returned lane path is accepted only under a lanes root this
    host vouches for with the expected lane tail, and a session is considered one pass at a time, with an
    attempts budget that only a pass doing real work spends.  A session anywhere else, and a mover
    that cannot answer, are left alone:  the mover never blocks a chat, and every failure lands in its log.
    The third part judges OpenCode's own tools, which carry no shell command and so never reached the
    guard:  by effective tool id, worktree_create is allowed only while this plugin's worktree strategy
    is registered, session_move is refused when its destination is the Code root, anything under it or a
    temp directory, and worktree_remove is refused when its directory is under a lanes root and is not
    this seat's own lane folder (a directory outside every lanes root, OpenCode's own worktree root
    included, is left alone).  The strategy puts a worktree of a fleet repo in the repo's lane (made or
    reused through the seat's lane tool, `lane path` deciding without side effects whether the repo is
    one of the fleet's), gives a third-party repo OpenCode's own detached worktree, lists the repo's
    lanes, and removes only a lane that carries this seat's name, with git and never rm -rf.  The hook
    judges a worktree_remove directory itself because OpenCode hands that strategy only the lanes it
    made:  a lane that already existed when the strategy was registered is removed by OpenCode's
    bundled git strategy, which would take any seat's.  Before each model call OpenCode asks the
    plugins' `context` hooks, and the event carries
    the system parts that call will send:  the plugin reads the session's directory there (the live build
    keeps it under `location`) and, for a session in the Code tree, pushes one short text part saying
    what the directory is and naming the lane command — once per session, again after its directory
    changes, never for the lanes root, a lane or anywhere else, and never at the cost of a model call
    (the callback does not throw).  A command still goes to the guard first:  under the tool's real
    name when that name says shell, and under `Bash` for any other tool, because the guard skips a name
    that carries no shell hint.  Every newer API is feature-detected:  a build without the strategy API,
    the Worktree export or the context hook keeps its guard and its mover, refuses worktree_create with
    the lane command, and logs once what it lacks.
    All of it derives paths from the plugin's own file and the home directory, so the text holds no home
    path and no credential, and this function takes no home to embed: the same text is right in every
    stable dir."""
    return """// Generated by fleet_lanes.install_tools.  Do not edit; run `python3 -m fleet_lanes.install_tools apply tools`.
// OpenCode V2 plugin, three parts:  a guard that denies fleet-repo checkouts in temp directories and the
// commands the secret guard blocks; a judge of OpenCode's own tools with the worktree strategy that keeps
// their worktrees on the lane map; and an older lane mover that reads session fields at the paths of an
// earlier build and so never moves anything (left unfixed; the strategy replaces it).  The guard registers
// tool execute.before and throws to refuse a call; OpenCode surfaces the throw to the model and does not
// run the tool.  A guard that cannot answer is a denial, never an allow.  The mover never blocks a chat.
import { appendFileSync, chmodSync, existsSync, lstatSync, mkdirSync, realpathSync, truncateSync } from "node:fs";
import { spawn } from "node:child_process";
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { homedir } from "node:os";
import { fileURLToPath } from "node:url";
import { Plugin } from "@opencode/plugin";
// The SDK is also taken as a namespace, read one export at a time:  `Worktree` is a later export of
// it, and a named import of an export a build's SDK lacks fails to link and takes the guard with it.
import * as Sdk from "@opencode/plugin";

const guardCommand = join(dirname(fileURLToPath(import.meta.url)), "..", "fleet-guard-hook");

type AnyRecord = Record<string, unknown>;

// Tool-call data and permission prompts are untrusted and walked recursively, so the walk
// carries bounds:  the depth, width and cycle ceilings apply to every payload, and the byte
// ceiling applies to the extracted command and to the whole permission prompt.  Anything
// over a ceiling is refused before it can exhaust the stack or the CPU ahead of the guard.
const MAX_COMMAND_INPUT_BYTES = 64 * 1024;
const MAX_COMMAND_INPUT_DEPTH = 16;
const MAX_COMMAND_INPUT_NODES = 1000;

// checkInputStructure refuses an untrusted document that is too deep, too wide or cyclic:
// the walk counts the nodes, measures the depth and finds a cycle, and it runs before any
// field of the document is read.
function checkInputStructure(value: unknown, label: string): void {
  const seen = new WeakSet<object>();
  let nodes = 0;
  const walk = (current: unknown, depth: number): void => {
    if (depth > MAX_COMMAND_INPUT_DEPTH) {
      throw new TypeError(`${label} exceeds the maximum depth`);
    }
    if (++nodes > MAX_COMMAND_INPUT_NODES) {
      throw new TypeError(`${label} exceeds the maximum element count`);
    }
    if (!current || typeof current !== "object") return;
    if (seen.has(current)) {
      throw new TypeError(`${label} contains a cycle`);
    }
    seen.add(current);
    if (Array.isArray(current)) {
      for (const item of current) walk(item, depth + 1);
    } else {
      const record = current as AnyRecord;
      for (const key of Object.keys(record)) walk(record[key], depth + 1);
    }
    seen.delete(current);
  };
  walk(value, 0);
}

function commandFrom(value: unknown): string | null {
  // Structural bounds guard the walk below;  the byte ceiling is applied to the extracted
  // command, not the whole payload.  The hook keys on the presence of a command rather
  // than a tool name because OpenCode's shell tool name is not confirmed (v2 research
  // recorded `shell`, current builds `bash`), and a file write or edit can legitimately
  // carry more than 64 KiB of content:  a whole-payload ceiling would deny a call the
  // guard never ruled on (sentry #757).
  checkInputStructure(value, "OpenCode tool input");
  const walk = (current: unknown): string | null => {
    if (typeof current === "string") return current;
    if (Array.isArray(current)) {
      return current.every((v) => typeof v === "string") ? current.join(" ") : null;
    }
    if (!current || typeof current !== "object") return null;
    const record = current as AnyRecord;
    for (const key of ["command", "cmd", "CommandLine", "commandLine", "script"]) {
      const found = walk(record[key]);
      if (found) return found;
    }
    for (const key of ["tool_input", "toolInput", "input", "args"]) {
      const found = walk(record[key]);
      if (found) return found;
    }
    return null;
  };
  const command = walk(value);
  if (command !== null && Buffer.byteLength(command, "utf8") > MAX_COMMAND_INPUT_BYTES) {
    throw new TypeError("OpenCode command input exceeds 64 KiB");
  }
  return command;
}

function cwdFrom(value: unknown, fallback: string): string {
  if (!value || typeof value !== "object") return fallback;
  const record = value as AnyRecord;
  for (const key of ["workdir", "cwd", "Cwd", "working_directory", "directory"]) {
    if (typeof record[key] === "string" && record[key]) return record[key] as string;
  }
  return fallback;
}

// The guard is the authorization source, so a guard that cannot answer is a denial, not an
// allow:  a timeout, a guard that will not start, and output we cannot read all reject, so a
// hung or missing fleet-guard-hook never reads as authorization.  Nothing here resolves null
// except a guard that answered and did not deny.
const GUARD_TIMEOUT_MS = 5000;

// A child that ignores SIGTERM must not outlive the runner:  after the grace period the
// child is SIGKILLed,  and the runner waits for its close so the child is reaped on the
// interruption paths as well as on the timeout path.
const GUARD_KILL_GRACE_MS = 500;

class GuardFailure extends Error {
  readonly exitCode: number;
  constructor(message: string, exitCode: number) {
    super(message);
    this.name = "GuardFailure";
    this.exitCode = exitCode;
  }
}

// The tool name goes with the command:  a shell-like tool's real name when the build names it, else
// `Bash`, which is what the guard has always been asked with and what it answers the same way.
function runGuard(command: string, cwd: string, toolName: string = "Bash"): Promise<string | null> {
  return new Promise((resolve, reject) => {
    let terminateChild = () => {};
    try {
      const child = spawn(guardCommand, ["--format", "claude"], { stdio: ["pipe", "pipe", "ignore"] });
      let out = "";
      let settled = false;
      let timer: ReturnType<typeof setTimeout> | undefined;
      let killTimer: ReturnType<typeof setTimeout> | undefined;
      // `child.killed` only says a signal was SENT,  not that the child died,  so liveness
      //  is read off the exit state:  a child still running has neither code nor signal.
      const alive = () => child.exitCode === null && child.signalCode === null;
      const cleanup = () => {
        if (timer !== undefined) clearTimeout(timer);
        process.off("exit", onParentExit);
        process.off("SIGINT", onParentSignal as () => void);
        process.off("SIGTERM", onParentSignal as () => void);
      };
      // SIGTERM first,  then SIGKILL if the child is still there after the grace period,
      //  so a guard that ignores SIGTERM cannot outlive the runner.
      const terminate = () => {
        if (alive()) child.kill("SIGTERM");
        if (killTimer === undefined) {
          killTimer = setTimeout(() => {
            killTimer = undefined;
            if (alive()) child.kill("SIGKILL");
          }, GUARD_KILL_GRACE_MS);
        }
      };
      terminateChild = terminate;
      const onParentExit = () => terminate();
      // An interruption is not a reason to leave the guard running:  terminate the child
      //  first,  drop our own handlers so the signal takes its normal course,  then re-raise.
      const onParentSignal = (signal: NodeJS.Signals) => {
        terminate();
        cleanup();
        process.kill(process.pid, signal);
      };
      const fail = (error: GuardFailure) => {
        if (settled) return;
        settled = true;
        terminate();
        cleanup();
        reject(error);
      };
      const succeed = (reason: string | null) => {
        if (settled) return;
        settled = true;
        if (killTimer !== undefined) clearTimeout(killTimer);
        killTimer = undefined;
        cleanup();
        resolve(reason);
      };
      process.once("exit", onParentExit);
      process.once("SIGINT", onParentSignal as () => void);
      process.once("SIGTERM", onParentSignal as () => void);
      timer = setTimeout(() => {
        fail(new GuardFailure(`fleet guard at ${guardCommand} timed out after ${GUARD_TIMEOUT_MS}ms`, 124));
      }, GUARD_TIMEOUT_MS);
      child.on("error", (error: Error) => {
        const code = (error as NodeJS.ErrnoException).code === "ENOENT" ? 127 : 1;
        fail(new GuardFailure(`fleet guard at ${guardCommand} failed to start: ${error.message}`, code));
      });
      child.stdout.on("data", (chunk: Buffer) => {
        out += chunk.toString();
      });
      child.stdin.on("error", (error: Error) => {
        fail(new GuardFailure(`fleet guard at ${guardCommand} input failed: ${error.message}`, 1));
      });
      child.on("close", (code, signal) => {
        if (settled) return;
        try {
          // The guard answers an ALLOW with nothing at all:  it prints a decision only
          // when it denies.  Empty output is therefore an allow,  not a broken answer,
          // and parsing it as JSON turned every allowed call into a denial with
          // "Unexpected EOF" (the plugin was registered but unusable).  It is an allow
          // ONLY when the guard exited cleanly:  a crashed, signalled or killed guard
          // printed nothing because it never answered, and reading that as an allow would
          // skip every lane and secret check.
          if (out.trim() === "") {
            if (code === 0 && signal === null) {
              succeed(null);
              return;
            }
            fail(
              new GuardFailure(
                `fleet guard at ${guardCommand} exited without an answer (code ${
                  code === null ? "none" : code
                }, signal ${signal === null ? "none" : signal})`,
                code || 1,
              ),
            );
            return;
          }
          const body = JSON.parse(out) as AnyRecord;
          if (!body || typeof body !== "object" || Array.isArray(body)) {
            throw new Error("response is not an object");
          }
          const hook = body.hookSpecificOutput as AnyRecord | undefined;
          const reason = hook?.permissionDecisionReason;
          succeed(
            hook?.permissionDecision === "deny" && typeof reason === "string" ? reason : null,
          );
        } catch (error) {
          fail(
            new GuardFailure(
              `fleet guard at ${guardCommand} returned invalid output: ${
                error instanceof Error ? error.message : String(error)
              }`,
              1,
            ),
          );
        }
      });
      child.stdin.end(JSON.stringify({ tool_name: toolName, tool_input: { command }, cwd }));
    } catch (error) {
      terminateChild();
      reject(
        new GuardFailure(
          `fleet guard at ${guardCommand} failed to start: ${
            error instanceof Error ? error.message : String(error)
          }`,
          127,
        ),
      );
    }
  });
}

// ---------------------------------------------------------------------------
// The lane mover.  OpenCode files the worktrees of its own task tool (and the
// worktrees a chat is moved into) under ~/.local/share/opencode/worktree/, and a
// session that lives there sits outside the fleet lane layout for its whole life
// unless something moves it.  The model's own session_move tool only runs when
// someone thinks of it, so this half moves the session itself:  shortly after a
// session starts, its directory is read, and a directory under that worktree
// root is moved into $FLEET_LANES_ROOT/<Repo>/opencode-<slug> — the lane created
// or reused through the seat's own lane tool with AGENT_SEAT=OPENCODE, and the
// session relocated with the same session.move call the session_move tool
// performs.  The repo comes from the worktree's origin remote, so no repo list
// lives here; the slug comes from the session title (a fleet letter prefix
// stripped, lowercased kebab, at most 40 characters) with the session's own
// OpenCode slug as fallback, so spaces and mixed case in worktree names never
// reach the lane name.  A session whose directory is anywhere else is never
// touched, a session already in flight is never moved twice, and a mover that
// cannot answer never blocks the chat:  every failure is logged and dropped.
// ---------------------------------------------------------------------------

// One engine per process.  OpenCode loads this file once for every directory it
// serves and tells every copy the events of every session, so the copies share
// one engine through globalThis (the letter plugin's pattern), each copy hands
// the engine its own session handle, and every call tries each handle until one
// answers:  a miss, an error or a hang on one copy moves on to the next, and a
// call that hangs cannot hold the loop.
const LANE_MOVE_SLOT = Symbol.for("fleet-lane-guard.lane-move");
type LaneMoveHandle = {
  get: (sid: string) => Promise<AnyRecord>;
  move: (sid: string, directory: string) => Promise<unknown>;
};
type LaneMoveEngine = { handles: LaneMoveHandle[] };

// A `--title` rename lands within a moment of session.created; a TUI chat is
// titled from its first prompt.  A titled session moves after this settle; an
// untitled one waits for its first prompt (a short poll for the title OpenCode
// derives from it), because a lane named from the title reads far better than
// one named from OpenCode's random slug, and a chat that has not prompted yet
// has not started working where it sits.  A session that never prompts is moved
// anyway after LANE_MOVE_FALLBACK_MS, so every session in the worktree root
// lands in a lane whether it prompts or not.  Nudges carry a priority so a
// prompt or rename that arrives while a slower timer is pending supersedes it
// instead of being dropped by it, and the one consider of a session at a time
// takes one rerun for whatever arrived while it was in flight.  Only a pass
// that does real work spends one of LANE_MOVE_ATTEMPTS;  an untitled deferral
// is free.
const LANE_MOVE_SETTLE_MS = 1500;
const LANE_MOVE_PROMPT_POLL_MS = 400;
const LANE_MOVE_PROMPT_POLLS = 5;
const LANE_MOVE_ATTEMPTS = 3;
const LANE_MOVE_FALLBACK_MS = 90_000;
const LANE_MOVE_SESSIONS = 2000;
const LANE_MOVE_LOG_BYTES = 512 * 1024;
const LANE_MOVE_HANDLE_TIMEOUT_MS = 5000;
const LANE_MOVE_PRIORITY_FALLBACK = 0;
const LANE_MOVE_PRIORITY_SETTLE = 1;
const LANE_MOVE_PRIORITY_PROMPT = 2;

// Lane creation is bounded:  at most two lane children at once, and one
// creation per repo/slug key, so a burst of session.created events cannot fan
// out into a burst of three-minute children.
const LANE_CREATE_CONCURRENT = 2;

// The fallback wait, overridable for a test the way the lane command is.
const fallbackWait = Number(process.env.OPENCODE_LANE_MOVE_FALLBACK_MS);
const LANE_MOVE_FALLBACK_WAIT_MS =
  Number.isFinite(fallbackWait) && fallbackWait > 0 ? fallbackWait : LANE_MOVE_FALLBACK_MS;

// The seat's lane command, as the letter plugin takes its hook command:  an
// environment override for a test or an unusual layout, else the home's own
// `apps/lane` wrapper, which is the stable copy on every fleet host.
function laneCommand(): string {
  const override = process.env.OPENCODE_LANE_CMD;
  return typeof override === "string" && override.trim() ? override.trim() : join(homedir(), "apps", "lane");
}

// The log lives in the seat's own state directory, never inside the managed package:
// the package directory is replaced atomically by `install_tools apply tools`, so a log
// written there would make the directory look foreign (and the installer would refuse)
// and every refresh would destroy the log.
function laneMoveLogPath(): string {
  return join(homedir(), ".local", "state", "fleet-lanes", "lane-move.log");
}

// The log is the seat's own private record of every lane move, so the directory that
// holds it is created owner-only (mode 0700;  the umask can only take bits away from
// that) and is never used through a symlink, which would put the log wherever another
// user pointed it.  lstat does not follow a link, so a symlinked directory is a link
// here and not a directory.  Only the log's own directory is checked:  the seat's home
// path may itself sit under a symlink (a shared volume, a linked home), and that is
// the seat's own business.  The state directory above it is shared with other
// applications, so it keeps the permissions a plain directory gets and only the leaf
// that holds the log is owner-only.
function laneMoveLogDirOk(dir: string): boolean {
  try {
    const info = lstatSync(dir);
    return info.isDirectory() && !info.isSymbolicLink();
  } catch {
    return false;
  }
}

function laneMoveLog(kind: string, fields: Record<string, unknown>): void {
  try {
    const path = laneMoveLogPath();
    const dir = dirname(path);
    try {
      // The state directory above the log belongs to other applications too, so it is
      // created with the default permissions.  Making it recursively would hand every
      // ancestor it creates the same restrictive mode and lock down shared state.
      mkdirSync(dirname(dir), { recursive: true });
    } catch {
      // a shared parent that cannot be made is not worth a chat
    }
    try {
      mkdirSync(dir, { mode: 0o700 });
    } catch {
      // the log directory may already be there
    }
    if (!laneMoveLogDirOk(dir)) {
      // a log directory that is not a real directory is not a place to write the log
      return;
    }
    try {
      // a directory made before the rule tightened is tightened now
      chmodSync(dir, 0o700);
    } catch {
      // a directory that cannot be tightened is still the seat's own
    }
    try {
      const info = lstatSync(path);
      if (info.isSymbolicLink()) {
        // a log file that is a symlink is not a place to write the log
        return;
      }
      if (info.size > LANE_MOVE_LOG_BYTES) truncateSync(path, 0);
    } catch {
      // a log that is not there yet is fine
    }
    appendFileSync(path, JSON.stringify({ t: new Date().toISOString(), kind, ...fields }) + "\\n");
  } catch {
    // a log that cannot be written is not worth a chat
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolveSleep) => setTimeout(resolveSleep, ms));
}

// The first handle that answers wins:  a miss, an error or a hang on one copy
// is a reason to try the next, and a hang cannot hold the loop — each attempt
// is raced against a short timeout and read as a miss.  A null answer is a miss
// too (the session is not known to that copy), not an answer to return.
const LANE_MOVE_TIMED_OUT = Symbol("lane-move-handle-timeout");

async function anyHandle(
  handles: LaneMoveHandle[],
  call: (handle: LaneMoveHandle) => Promise<unknown>,
): Promise<unknown> {
  let last = "no lane-move handle answered";
  for (const handle of handles) {
    try {
      const answer = await Promise.race([
        call(handle),
        sleep(LANE_MOVE_HANDLE_TIMEOUT_MS).then((): typeof LANE_MOVE_TIMED_OUT => LANE_MOVE_TIMED_OUT),
      ]);
      if (answer === LANE_MOVE_TIMED_OUT) {
        last = "lane-move handle timed out";
        continue;
      }
      if (answer === null || answer === undefined) {
        last = "lane-move handle had no answer";
        continue;
      }
      return answer;
    } catch (error) {
      last = error instanceof Error ? error.message : String(error);
    }
  }
  throw new Error(last);
}

// `true` only for a directory inside OpenCode's own worktree root:  the one
// place a session starts outside the fleet layout.  Both sides are resolved, so
// a spelling with spaces or mixed case ("UI Improvement B") compares the same
// way any other does.
function inInternalWorktree(directory: string): boolean {
  if (typeof directory !== "string" || !directory) return false;
  const root = resolve(homedir(), ".local", "share", "opencode", "worktree") + sep;
  return resolve(directory).startsWith(root);
}

// The repo name from a worktree's origin URL, for the three shapes remotes
// take:  https://host[:port]/Owner/Repo.git, ssh://git@host[:port]/Owner/Repo.git,
// and the scp-style git@host:Owner/Repo.git, where the colon separates host
// from path instead of naming a port.  The scheme and any credentials are cut
// with it;  a colon is treated as a path separator only in the scp shape, and
// the name is the last path segment after `.git` is stripped, so an owner is
// never folded into it.  Only the name comes back — a URL can carry a
// credential, so the URL itself is never logged.
function repoFromRemoteUrl(url: string): string | null {
  let body = String(url).trim().replace(/\\.git$/i, "");
  const scheme = body.indexOf("://");
  if (scheme >= 0) body = body.slice(scheme + 3);
  else {
    const scpColon = body.indexOf(":");
    if (scpColon >= 0) body = body.slice(scpColon + 1);
  }
  const segments = body.split("/").filter((segment) => segment.length > 0);
  if (segments.length < 2) return null;
  const name = segments[segments.length - 1].replace(/[^A-Za-z0-9._-]/g, "");
  if (!name || name === "." || name === ".." || name.startsWith("-")) return null;
  return name;
}

function runBounded(
  command: string,
  args: string[],
  timeoutMs: number,
  env?: Record<string, string>,
): Promise<{ code: number; out: string }> {
  return new Promise((resolveRun) => {
    let out = "";
    let done = false;
    let killTimer: ReturnType<typeof setTimeout> | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let child;
    try {
      child = env ? spawn(command, args, { stdio: ["ignore", "pipe", "pipe"], env }) : spawn(command, args, { stdio: ["ignore", "pipe", "pipe"] });
    } catch {
      resolveRun({ code: 127, out: "" });
      return;
    }
    const finish = (code: number) => {
      if (done) return;
      done = true;
      if (timer !== undefined) clearTimeout(timer);
      if (killTimer !== undefined) clearTimeout(killTimer);
      resolveRun({ code, out });
    };
    timer = setTimeout(() => {
      try {
        child.kill("SIGTERM");
      } catch {}
      killTimer = setTimeout(() => {
        killTimer = undefined;
        try {
          child.kill("SIGKILL");
        } catch {}
      }, 500);
    }, timeoutMs);
    child.on("error", () => finish(127));
    child.stdout.on("data", (chunk: Buffer) => {
      out += chunk.toString();
    });
    child.stderr.on("data", (chunk: Buffer) => {
      out += chunk.toString();
    });
    child.on("close", (code) => finish(code === null ? 1 : code));
  });
}

async function repoOfWorktree(directory: string): Promise<string | null> {
  // `-C` takes the directory as its own argument, so a value that reads as a
  // flag would be re-parsed by git;  a worktree directory is always absolute.
  if (typeof directory !== "string" || !directory || directory.startsWith("-")) return null;
  const { code, out } = await runBounded("git", ["-C", directory, "remote", "get-url", "origin"], 5000);
  if (code !== 0) return null;
  return repoFromRemoteUrl(out.split("\\n")[0] ?? "");
}

// Create the lane when it is not there yet, or get the path of the one that
// exists:  `lane new` is idempotent ("already exists, nothing changed") and
// answers with the lane path on its last output line.  The child always runs
// with AGENT_SEAT=OPENCODE — the seat whose lane prefix `opencode-` is — and the
// environment's own roots pass through, so a host that names its lanes volume in
// FLEET_LANES_ROOT is followed and a host that relies on the home default works.
// Creations are bounded (LANE_CREATE_CONCURRENT children at once) and one
// creation runs per repo/slug key, so a burst of sessions shares one lane
// child.  The answer is accepted only when it is the lane this call asked for
// under a lanes root this plugin vouches for, so a crafted remote cannot steer
// session.move outside the lanes root.
const laneGate = {
  running: 0,
  queue: [] as Array<() => void>,
  inflight: new Map<string, Promise<string | null>>(),
};

function lanesRoots(): string[] {
  const roots: string[] = [];
  const fromEnv = process.env.FLEET_LANES_ROOT;
  if (typeof fromEnv === "string" && fromEnv.trim()) roots.push(resolve(fromEnv.trim()));
  roots.push(resolve(homedir(), "apps", "lanes"));
  return roots;
}

function realOf(path: string): string {
  try {
    return realpathSync(path);
  } catch {
    return path;
  }
}

function laneShapeOk(repo: string, slug: string): boolean {
  const safe = (value: string) => /^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(value) || /^[a-z0-9][a-z0-9-]*$/.test(value);
  return safe(repo) && safe(slug);
}

function lanePathAccepted(lanePath: string, repo: string, slug: string): boolean {
  const expectedTail = [repo, "opencode-" + slug].join(sep);
  const where = resolve(lanePath);
  if (!where.endsWith(expectedTail)) return false;
  for (const root of lanesRoots()) {
    for (const [spelling, under] of [[where, root], [realOf(where), realOf(root)]] as const) {
      if (spelling === under) continue;
      if (spelling.startsWith(under + sep)) return true;
    }
  }
  return false;
}

function ensureLane(repo: string, slug: string, base: string = ""): Promise<string | null> {
  if (!laneShapeOk(repo, slug)) return Promise.resolve(null);
  const key = repo + "/" + slug + (base ? "@" + base : "");
  const existing = laneGate.inflight.get(key);
  if (existing) return existing;
  const childEnv = laneChildEnv();
  const creation = new Promise<string | null>((resolveCreation) => {
    const start = () => {
      laneGate.running += 1;
      runBounded(laneCommand(), base ? ["new", repo, slug, "--base", base] : ["new", repo, slug], 180000, childEnv).then(
        ({ code, out }) => {
          laneGate.running -= 1;
          const next = laneGate.queue.shift();
          if (next !== undefined) next();
          if (code !== 0) {
            resolveCreation(null);
            return;
          }
          const lines = out.split("\\n").map((line) => line.trim()).filter(Boolean);
          let path: string | null = null;
          for (let i = lines.length - 1; i >= 0 && path === null; i--) {
            const line = lines[i];
            if (line.startsWith("/")) path = line;
            else {
              const after = /[: ](\\/\\S+)$/.exec(line);
              if (after) path = after[1];
            }
          }
          resolveCreation(path !== null && lanePathAccepted(path, repo, slug) ? path : null);
        },
        () => {
          laneGate.running -= 1;
          const next = laneGate.queue.shift();
          if (next !== undefined) next();
          resolveCreation(null);
        },
      );
    };
    if (laneGate.running < LANE_CREATE_CONCURRENT) start();
    else laneGate.queue.push(start);
  });
  laneGate.inflight.set(key, creation);
  const forget = () => {
    laneGate.inflight.delete(key);
  };
  creation.then(forget, forget);
  return creation;
}

// The environment of every lane child, the mover's and the worktree strategy's alike, so `lane path`
// and `lane new` are always asked as the same seat:  this process's own, with AGENT_SEAT=OPENCODE —
// the seat whose lane prefix `opencode-` is (LANE_SEAT_FOLDER below).
function laneChildEnv(): Record<string, string> {
  return { ...process.env, AGENT_SEAT: "OPENCODE" } as Record<string, string>;
}

// The lane slug from the session title:  a fleet letter prefix ("AB: ") is
// stripped, everything outside lowercase letters and digits folds to one dash,
// and the result is cut to the 40 characters `lane new` accepts.  A title that
// leaves nothing falls back to the session's own OpenCode slug.
function laneSlug(title: string, fallback: string): string {
  const kebab = (value: string) =>
    value
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+/, "")
      .slice(0, 40)
      .replace(/-+$/, "");
  let base = typeof title === "string" ? title.trim() : "";
  const lettered = /^[A-Za-z]{2}: /.exec(base);
  if (lettered) base = base.slice(lettered[0].length);
  base = kebab(base);
  if (!base) base = kebab(typeof fallback === "string" ? fallback : "");
  return base || "session";
}

type MoveState = {
  attempts: number; // passes that did (or tried) real work
  fallback?: boolean; // the pending pass is the untitled fallback
  priority?: number; // the pending timer's priority
  inFlight?: boolean; // a consider is running for this session
  rerun?: boolean; // an event arrived while a pass was in flight
  timer?: ReturnType<typeof setTimeout>;
};

class LaneMover {
  readonly handles: LaneMoveHandle[];
  readonly states = new Map<string, MoveState>();

  constructor(handles: LaneMoveHandle[]) {
    this.handles = handles;
  }

  forgetOldest(): void {
    while (this.states.size > LANE_MOVE_SESSIONS) {
      const oldest = this.states.keys().next().value;
      if (oldest === undefined) break;
      const dropped = this.states.get(oldest);
      if (dropped !== undefined && dropped.timer !== undefined) clearTimeout(dropped.timer);
      this.states.delete(oldest);
    }
  }

  // A nudge from an event:  a prompt or rename supersedes whatever slower timer
  // is pending (a session that just earned its title moves now, not at the
  // fallback tick), a lower-priority nudge never displaces a pending higher
  // one, and a nudge for a session already being considered marks one rerun
  // instead of dropping.
  nudge(sid: string, delayMs: number, priority: number): void {
    if (!sid) return;
    this.forgetOldest();
    let state = this.states.get(sid);
    if (state === undefined) {
      state = { attempts: 0 };
      this.states.set(sid, state);
    }
    if (state.inFlight) {
      state.rerun = true;
      return;
    }
    if (state.timer !== undefined) {
      if ((state.priority ?? LANE_MOVE_PRIORITY_FALLBACK) >= priority) return;
      clearTimeout(state.timer);
      state.timer = undefined;
    }
    this.schedule(state, sid, delayMs, priority);
  }

  private schedule(state: MoveState, sid: string, delayMs: number, priority: number): void {
    if (state.timer !== undefined) clearTimeout(state.timer);
    state.priority = priority;
    state.fallback = priority === LANE_MOVE_PRIORITY_FALLBACK;
    const bound = state;
    bound.timer = setTimeout(() => {
      bound.timer = undefined;
      bound.priority = undefined;
      const fallback = bound.fallback === true;
      void this.pass(sid, fallback).catch((error: unknown) => {
        laneMoveLog("error", { session: sid, error: error instanceof Error ? error.message : String(error) });
      });
    }, delayMs);
  }

  // One consideration of one session, serialized per session id:  a nudge that
  // arrives while a pass is in flight marks one rerun instead of starting a
  // second concurrent pass, so a lane is never created or a session never moved
  // twice at once.
  private async pass(sid: string, fallback: boolean): Promise<void> {
    const state = this.states.get(sid);
    if (state === undefined) return;
    if (state.inFlight) {
      state.rerun = true;
      return;
    }
    state.inFlight = true;
    let deferred = false;
    try {
      deferred = (await this.consider(sid, fallback, state)) === "deferred";
    } catch (error) {
      laneMoveLog("error", { session: sid, error: error instanceof Error ? error.message : String(error) });
    } finally {
      state.inFlight = false;
    }
    if (deferred) {
      // The fallback pass answers if no prompt ever comes;  a rerun marked
      // while this pass ran then supersedes it, because its priority is higher
      // and only one timer is left pending.
      this.nudge(sid, LANE_MOVE_FALLBACK_WAIT_MS, LANE_MOVE_PRIORITY_FALLBACK);
      if (state.rerun) this.nudge(sid, LANE_MOVE_PROMPT_POLL_MS, LANE_MOVE_PRIORITY_PROMPT);
    } else if (state.rerun) {
      state.rerun = false;
      this.nudge(sid, LANE_MOVE_PROMPT_POLL_MS, LANE_MOVE_PRIORITY_PROMPT);
    }
  }

  async consider(sid: string, fallback: boolean, state: MoveState): Promise<"moved" | "deferred" | "done"> {
    const info = (await anyHandle(this.handles, (h) => h.get(sid))) as AnyRecord;
    // Left unfixed on purpose: v2.1.1 answers session.get with location.directory and time.archived, so these
    // top-level reads are always empty and the mover never moves; the `fleet-lane` worktree strategy replaces it (AFC-1020).
    const directory = typeof info.directory === "string" ? info.directory : "";
    if (!inInternalWorktree(directory)) return "done";
    const archived = info.time_archived;
    if (typeof archived === "number" && archived > 0) return "done";
    // A short poll for the title:  OpenCode names a chat from its first prompt,
    // so the name may be a moment behind the nudge that carried it.
    let title = typeof info.title === "string" ? info.title : "";
    for (let i = 0; !title && i < LANE_MOVE_PROMPT_POLLS; i++) {
      await sleep(LANE_MOVE_PROMPT_POLL_MS);
      const fresh = (await anyHandle(this.handles, (h) => h.get(sid))) as AnyRecord;
      title = fresh && typeof fresh.title === "string" ? fresh.title : "";
    }
    if (!title && !fallback) {
      // Still unnamed:  wait for the first prompt (the fallback pass answers if
      // it never comes), so the lane is named from the chat's own words rather
      // than OpenCode's random slug.  A deferral is free:  it spends no
      // attempt, so events that arrive untitled cannot use the budget up.
      laneMoveLog("deferred", { session: sid, directory });
      return "deferred";
    }
    if (state.attempts >= LANE_MOVE_ATTEMPTS) {
      laneMoveLog("gave-up", { session: sid });
      return "done";
    }
    state.attempts += 1;
    const slug = laneSlug(title, typeof info.slug === "string" ? info.slug : "");
    const repo = await repoOfWorktree(directory);
    if (!repo) {
      laneMoveLog("no-repo", { session: sid, directory });
      return "done";
    }
    const lanePath = await ensureLane(repo, slug);
    if (!lanePath) {
      laneMoveLog("no-lane", { session: sid, repo, slug });
      return "done";
    }
    if (resolve(lanePath) === resolve(directory)) {
      laneMoveLog("already-there", { session: sid, lane: lanePath });
      return "done";
    }
    try {
      await anyHandle(this.handles, (h) => h.move(sid, lanePath));
      laneMoveLog("moved", { session: sid, repo, slug, from: directory, to: lanePath });
      return "moved";
    } catch (error) {
      laneMoveLog("move-refused", {
        session: sid,
        lane: lanePath,
        error: error instanceof Error ? error.message : String(error),
      });
      return "done";
    }
  }
}

// Join the one engine of this process and listen on this copy's event stream.
// The stream ends with the directory, so a broken stream is retried a few times
// before this copy gives up;  the other copies keep the engine fed.
function startLaneMove(ctx: AnyRecord): void {
  try {
    if (typeof ctx.event?.subscribe !== "function") return;
    if (typeof ctx.session?.get !== "function" || typeof ctx.session?.move !== "function") {
      laneMoveLog("unsupported", { reason: "this OpenCode build exposes no session.get/session.move" });
      return;
    }
    const shared = globalThis as AnyRecord;
    let engine = shared[LANE_MOVE_SLOT] as
      | (LaneMoveEngine & { mover?: LaneMover; lookups?: Map<string, Promise<string>> })
      | undefined;
    if (engine === undefined) {
      engine = { handles: [] };
      engine.mover = new LaneMover(engine.handles);
      shared[LANE_MOVE_SLOT] = engine;
      laneMoveLog("engine", { started: true });
    }
    const handle: LaneMoveHandle = {
      get: async (sid) => {
        // A miss throws so anyHandle tries the next copy;  swallowing it here
        // would end the fallback at the first handle.
        const info = (await ctx.session.get({ sessionID: sid })) as AnyRecord | null;
        if (info === null || info === undefined) {
          throw new Error("session " + sid + " is not known to this copy");
        }
        return info;
      },
      move: (sid, directory) => ctx.session.move({ sessionID: sid, directory }),
    };
    engine.handles.push(handle);
    const stop = new AbortController();
    void (async () => {
      for (let attempt = 0; attempt < 5; attempt++) {
        try {
          const mover = engine!.mover as LaneMover;
          for await (const event of ctx.event.subscribe({ signal: stop.signal }) as AsyncIterable<AnyRecord>) {
            try {
              const type = typeof event?.type === "string" ? event.type : "";
              const sid = typeof event?.data?.sessionID === "string" ? event.data.sessionID : "";
              if (!sid) continue;
              // A new session, a first prompt (and the title it earns), and a
              // rename all nudge the same consideration;  the prompt's priority
              // supersedes a pending settle or fallback timer, the mover
              // serializes per session, and the attempts budget is only spent
              // by passes that do real work.
              if (type === "session.created") mover.nudge(sid, LANE_MOVE_SETTLE_MS, LANE_MOVE_PRIORITY_SETTLE);
              else if (type === "session.inbox.enqueued" || type === "session.renamed") {
                mover.nudge(sid, 200, LANE_MOVE_PRIORITY_PROMPT);
              }
            } catch {
              // one bad event is not a broken stream
            }
          }
          return;
        } catch (error) {
          if (stop.signal.aborted) return;
          laneMoveLog("subscribe", { error: error instanceof Error ? error.message : String(error) });
          await sleep(2000 * (attempt + 1));
        }
      }
    })().catch(() => {});
  } catch (error) {
    laneMoveLog("setup", { error: error instanceof Error ? error.message : String(error) });
  }
}

// ---------------------------------------------------------------------------
// The built-ins, the worktree strategy and the off-map notice.  OpenCode's own
// tools carry no shell command, so the command walk never saw them:  the built-in
// worktree_create ran `git worktree add --detach` under OpenCode's own worktree
// root straight out of an integration tree, session_move could park a chat in an
// integration tree or in temp, and neither reached the guard.  They are judged
// here by their effective tool id, which the live V2 build spells
// `opencode_worktree_create` (a namespace's dots become underscores) and an
// older one spells bare.
//
// worktree_create is allowed only while this plugin's worktree strategy is
// registered, because the strategy is what puts the worktree on the lane map;
// without it the call is refused with the lane command to run instead.
// session_move is refused when its destination is the Code root, anything under
// it (an integration tree, or inside one), or a temp directory, and allowed
// everywhere else.  worktree_remove is judged by its directory:  under a lanes
// root only this seat's own lane folder passes, and a directory anywhere else is
// untouched.  The strategy's remove checks the lane it is asked to remove, but
// OpenCode hands that strategy only the lanes it made, so a lane that already
// existed when the strategy was registered would be removed by OpenCode's
// bundled git strategy, which takes any seat's;  the hook is what closes that.
//
// The strategy is the same rule seen from OpenCode's side.  Asked to create a
// worktree, it answers with the repo's lane for a fleet repo (made or reused
// through the seat's lane tool, with `lane path` deciding without side effects
// whether the repo is one of the fleet's) and with OpenCode's own detached
// worktree for a third-party one;  asked to list, it names the repo's lanes;
// asked to remove, it removes only a lane that carries this seat's name, with
// git and never rm -rf.  A build without the strategy API, or a registration
// that fails, is logged and leaves worktree_create refused and the rest as it
// was.
//
// Every newer API is read through its feature test, never assumed:  a build
// without it keeps its guard and its mover and simply has nothing to judge
// the built-ins with.
// ---------------------------------------------------------------------------

// `Worktree` is a later export of the SDK, so it is read off the namespace rather
// than imported by name (a named import of an export a build lacks fails to link
// and takes the guard down with it).  Where it is missing a refusal is a plain
// Error, which OpenCode wraps in the same OperationError on the way to the model.
const OperationError = ((Sdk as AnyRecord).Worktree as AnyRecord | undefined)?.OperationError as
  | (new (args: { message: string; forceRequired?: boolean }) => Error)
  | undefined;

function strategyRefusal(message: string, forceRequired = false): Error {
  return typeof OperationError === "function"
    ? new OperationError({ message, forceRequired })
    : new Error(message);
}

type BuiltinTool = "worktree_create" | "worktree_remove" | "session_move" | "";

// The built-in a tool id names, by exact or suffixed match:  `worktree_create` and
// `opencode_worktree_create` both read as worktree_create.  Anything else is "",
// and is not this plugin's to judge.
function builtinTool(tool: unknown): BuiltinTool {
  if (typeof tool !== "string") return "";
  const id = tool.trim().toLowerCase();
  for (const name of ["worktree_create", "worktree_remove", "session_move"]) {
    if (id === name || id.endsWith("_" + name) || id.endsWith("." + name)) {
      return name as BuiltinTool;
    }
  }
  return "";
}

// The shell tool hints the guard itself keys on (its own _SHELL_TOOL_HINTS).  The
// guard reads a tool name carrying none of them as "not a shell call" and skips
// the command, so only a shell-like tool's real name is forwarded;  every other
// tool keeps `Bash` and is judged exactly as it was before the name was passed.
const SHELL_TOOL_HINTS = [
  "bash",
  "shell",
  "terminal",
  "run_command",
  "exec_command",
  "execute_command",
  "start_process",
];

function shellToolName(tool: unknown): string {
  if (typeof tool !== "string") return "";
  const low = tool.trim().toLowerCase();
  return SHELL_TOOL_HINTS.some((hint) => low.includes(hint)) ? tool.trim() : "";
}

// The Code root, where the integration trees live:  named by the environment on a
// server host (FLEET_CODE_ROOT) and by the home on a Mac, the same two spellings
// lanesRoots() takes for the lanes root.  Empty only when neither can name a
// directory, and a judge that reads nothing there fails open.
function codeRoots(): string[] {
  const roots: string[] = [];
  const fromEnv = process.env.FLEET_CODE_ROOT;
  if (typeof fromEnv === "string" && fromEnv.trim()) roots.push(resolve(fromEnv.trim()));
  const home = homedir();
  if (home) roots.push(resolve(home, "Code"));
  return roots;
}

// The temp directories the lane map bans for a checkout:  the system ones, the
// macOS per-user temp tree, and whatever TMPDIR names unless it names the whole
// filesystem, which would read every directory as temp.
function tempRoots(): string[] {
  const roots = ["/tmp", "/private/tmp", "/var/tmp", "/var/folders"];
  const fromEnv = process.env.TMPDIR;
  if (typeof fromEnv === "string" && fromEnv.trim()) {
    const named = resolve(fromEnv.trim());
    if (named !== "/") roots.push(named);
  }
  return roots;
}

// `true` when `path` is a root or lies under one.  Both sides are compared spelled
// and resolved:  a root may be a symlink into a volume (where git and the lane
// tool print the real path), a path may be spelled through either name, and the
// four-way test is the one the lane-path check below already makes.
function underRoot(path: string, root: string): boolean {
  if (typeof path !== "string" || !path || !root) return false;
  for (const spelling of [resolve(path), realOf(path)]) {
    for (const under of [resolve(root), realOf(root)]) {
      if (spelling === under || spelling.startsWith(under + sep)) return true;
    }
  }
  return false;
}

function underAny(path: string, roots: string[]): string | null {
  for (const root of roots) {
    if (underRoot(path, root)) return root;
  }
  return null;
}

// The first `depth` components of `path` below `root`, or null when `path` is not
// exactly that deep below it:  ["Repo"] for an integration tree under the Code
// root, ["Repo", "seat-slug"] for a lane under a lanes root.  The root itself,
// and anything deeper or shallower than asked, reads null.  Both sides are
// compared spelled and resolved, the way underRoot does.
function componentsUnder(path: string, root: string, depth: number): string[] | null {
  if (typeof path !== "string" || !path || !root) return null;
  if (!Number.isInteger(depth) || depth < 1) return null;
  for (const spelling of [resolve(path), realOf(path)]) {
    for (const under of [resolve(root), realOf(root)]) {
      const below = relative(under, spelling);
      if (!below || below === ".." || below.startsWith(".." + sep) || isAbsolute(below)) continue;
      const parts = below.split(sep);
      if (parts.length === depth && parts.every((part) => part.length > 0)) return parts;
    }
  }
  return null;
}

// The lane command as the model is told to run it, and where the lane it prints
// lives:  the repo folder name and a lowercase kebab slug, under the lanes root
// the environment names.
function laneNewHint(): string {
  const roots = lanesRoots();
  const where = roots.length > 0 ? "; lanes live under " + roots[0] + "/<Repo>/" : "";
  return "`~/apps/lane new <app> <slug>` (<app> is the repo folder name, <slug> a short lowercase kebab name)" + where;
}

function worktreeCreateRefusal(): string {
  return (
    "OpenCode's own worktree would land off the lane map: it is made under OpenCode's own worktree " +
    "root, which is not a lane. Run " +
    laneNewHint() +
    " instead, and do the work in the lane it prints."
  );
}

function codeTreeRefusal(target: string, root: string): string {
  const itself = resolve(target) === resolve(root) || realOf(target) === realOf(root);
  const where =
    target + (itself ? " is the Code root, which holds the integration trees" : " is under the Code root, in an integration tree or inside one");
  return (
    where +
    ": they mirror origin's main, are never edited, and no session lives there. Keep this session in " +
    "its lane, or make one with " +
    laneNewHint() +
    " and move into the lane it prints. Reads in an integration tree are fine."
  );
}

function tempRefusal(target: string): string {
  return (
    target +
    " is a temp directory, and no session lives in temp: nothing there is tracked and it is swept. " +
    "Make a lane with " +
    laneNewHint() +
    " and move into the lane it prints."
  );
}

// The slots the plugin copies of one process share through globalThis, typed so a
// symbol indexes them (the lane-move engine is the one the mover keeps).
function sharedSlots(): Record<symbol, unknown> {
  return globalThis as unknown as Record<symbol, unknown>;
}

// Where a session's info keeps what the built-in judges read.  The live V2 build answers
// session.get with Session.Info, which holds the directory under `location` (and nothing
// of it at the top level, where an older answer kept it);  a flattened answer is read too,
// so neither shape misplaces a session.
function sessionDirectoryIn(info: unknown): string {
  const record = info as AnyRecord | null | undefined;
  if (!record) return "";
  const location = record.location as AnyRecord | undefined;
  if (typeof location?.directory === "string") return location.directory;
  return typeof record.directory === "string" ? record.directory : "";
}

// The directory of one session:  this copy's own answer first, then every copy's
// through the shared engine (a copy that does not serve the session answers with
// a miss).  One lookup per session is shared by every copy that asks at once,
// because a tool event reaches every copy's hook and each must not walk every
// handle again.  "" when nothing could read it.
async function sessionDirectoryOf(context: AnyRecord, sid: string): Promise<string> {
  if (!sid) return "";
  const read = (value: unknown): string => sessionDirectoryIn(value);
  const session = context.session as AnyRecord | undefined;
  try {
    if (typeof session?.get === "function") {
      const found = await Promise.race([
        Promise.resolve(session.get({ sessionID: sid }) as unknown).then(
          (value: unknown) => read(value),
          () => "",
        ),
        sleep(LANE_MOVE_HANDLE_TIMEOUT_MS).then(() => ""),
      ]);
      if (found) return found;
    }
  } catch {
    // this copy does not serve the session
  }
  const engine = sharedSlots()[LANE_MOVE_SLOT] as (LaneMoveEngine & { lookups?: Map<string, Promise<string>> }) | undefined;
  if (engine === undefined || engine.handles.length === 0) return "";
  let lookup = engine.lookups?.get(sid);
  if (lookup === undefined) {
    lookup = anyHandle(engine.handles, (handle) => handle.get(sid)).then(
      (info) => read(info),
      () => "",
    );
    const lookups = engine.lookups ?? new Map<string, Promise<string>>();
    engine.lookups = lookups;
    lookups.set(sid, lookup);
    const forget = () => {
      lookups.delete(sid);
    };
    lookup.then(forget, forget);
  }
  return lookup;
}

// Where a session_move would put the session, resolved the way OpenCode resolves
// it:  `~` is the home directory and a relative path is relative to the directory
// of the session being moved.  "" when nothing was asked for, and "?" when a
// relative destination has no directory to be relative to (never an answer, since
// every other answer is absolute).
// The names a session_move destination may arrive under.  `directory` is the documented one;  the others are
// spellings a client or an SDK has used, and a destination read under any of them is judged the same way.
const DESTINATION_KEYS = ["directory", "dir", "path", "destination", "target", "directoryPath", "newDirectory"];

function sessionMoveTarget(payload: AnyRecord, base: string): string {
  let asked = "";
  for (const key of DESTINATION_KEYS) {
    const value = payload?.[key];
    if (typeof value === "string" && value.trim()) {
      asked = value.trim();
      break;
    }
  }
  if (!asked) {
    // Nothing under a known name.  A value that reads like a path under another name is a destination
    // this cannot place, so it is never read as "nothing asked":  "?" asks for an absolute directory.
    for (const value of Object.values(payload ?? {})) {
      if (typeof value === "string" && /^(\\/|~|\\.{1,2})/.test(value.trim())) return "?";
    }
    return "";
  }
  let directory = asked;
  if (directory === "~") directory = homedir();
  else if (directory.startsWith("~/")) directory = join(homedir(), directory.slice(2));
  if (isAbsolute(directory)) return resolve(directory);
  return base ? resolve(base, directory) : "?";
}

// Why a session may not move to `target`, or null when it may:  the Code tree and
// temp are refused;  the lanes root, a lane, the home folder, scratch and a
// third-party repo are all allowed.  A Code root that cannot be named is not a
// reason to refuse anything.
function sessionMoveRefusalFor(target: string): string | null {
  const roots = codeRoots();
  if (roots.length > 0) {
    const code = underAny(target, roots);
    if (code !== null) return codeTreeRefusal(target, code);
  }
  return underAny(target, tempRoots()) !== null ? tempRefusal(target) : null;
}

async function sessionMoveRefusal(context: AnyRecord, payload: AnyRecord, sid: string): Promise<string | null> {
  const base = sid ? await sessionDirectoryOf(context, sid) : "";
  const target = sessionMoveTarget(payload, base);
  if (target === "?") {
    // A relative destination with no directory to be relative to cannot be placed
    // on the map, so the call is refused rather than guessed at.
    return unplacedRefusal();
  }
  return target ? sessionMoveRefusalFor(target) : null;
}

// What a call whose directory this guard cannot place is told, in one place for the two judges
// that read a directory the same way:  the session's directory could not be read for a relative
// destination, or the destination came under a name this guard cannot read.  An absolute or
// ~-spelled one needs no base, so that is what this asks for rather than guessing.
function unplacedRefusal(): string {
  return (
    "The destination could not be placed on the lane map:  the session's directory could not be read for a " +
    "relative destination, or the destination came under a name this guard cannot read. Give an absolute directory in " +
    "`directory`, or one that starts with ~."
  );
}

// ---------------------------------------------------------------------------
// The worktree strategy.
// ---------------------------------------------------------------------------

const WORKTREE_STRATEGY_ID = "fleet-lane";
// True in this copy only between a registration that succeeded and the end of the
// process:  the hook reads it to allow worktree_create.
let worktreeStrategyReady = false;
// What has been logged in this process about the strategy and about the notice, so
// each outcome is logged once however many copies of the plugin load.
const STRATEGY_SLOT = Symbol.for("fleet-lane-guard.worktree-strategy");
const NOTICE_SLOT = Symbol.for("fleet-lane-guard.off-map-notice");

type WorktreeCreateInput = { sourceDirectory: string; directory: string; branch?: string };
type WorktreeRemoveInput = { directory: string; force?: boolean };
type WorktreeListEntry = { directory: string; type: "root" | "worktree" };

const LANE_PATH_TIMEOUT_MS = 15000;
const GIT_WORKTREE_TIMEOUT_MS = 120000;

// The first line of a child's output:  git's, and the lane tool's, first sentence,
// which is the one that says what went wrong.
function firstLine(out: string): string {
  return out.split("\\n").map((line) => line.trim()).filter((line) => line.length > 0)[0] ?? "";
}

// The last line of a child's output that is an absolute path:  where `lane path`
// and `lane new` answer.
function lastPathLine(out: string): string | null {
  const lines = out.split("\\n").map((line) => line.trim());
  for (let i = lines.length - 1; i >= 0; i--) {
    if (lines[i].startsWith("/")) return lines[i];
  }
  return null;
}

// `<app>` for the lane tool, from a worktree's source, and whether that source is a fleet
// checkout by where it sits.  The folder name of an integration tree under the Code root and
// the <Repo> component of a lane under a lanes root are (rooted):  nothing else is put there.
// Anywhere else the repo name is read off the origin remote, which says what a repo is called
// and not whose it is, so its identity is read too (not rooted).  null names no repo.
type LaneApp = { app: string; rooted: boolean; identity?: string };

async function laneAppOf(source: string): Promise<LaneApp | null> {
  if (typeof source !== "string" || !source) return null;
  for (const root of codeRoots()) {
    const parts = componentsUnder(source, root, 1);
    if (parts !== null) return { app: parts[0], rooted: true };
  }
  for (const root of lanesRoots()) {
    const parts = componentsUnder(source, root, 2);
    if (parts !== null) return { app: parts[0], rooted: true };
  }
  const origin = await originOf(source);
  const app = origin === null ? null : repoFromRemoteUrl(origin);
  if (origin === null || app === null) return null;
  return { app, rooted: false, identity: remoteIdentity(origin) ?? undefined };
}

// The origin remote of a checkout as git prints it, to read a name or an identity off and for
// nothing else:  a URL can carry a credential, so it is never kept, logged or handed on.
async function originOf(directory: string): Promise<string | null> {
  if (typeof directory !== "string" || !directory || directory.startsWith("-")) return null;
  const { code, out } = await runBounded("git", ["-C", directory, "remote", "get-url", "origin"], 5000);
  return code === 0 ? (out.split("\\n")[0] ?? "") : null;
}

// What two URLs of one repository have in common, and nothing a credential can hide in:  host
// and path, lower-cased, without scheme, user or `.git`, with the scp-style colon read as the
// separator after the host.
function remoteIdentity(url: string): string | null {
  let body = String(url).trim().toLowerCase().replace(/\\.git$/, "");
  const scheme = body.indexOf("://");
  if (scheme >= 0) body = body.slice(scheme + 3);
  const user = body.lastIndexOf("@");
  const slash = body.indexOf("/");
  if (user >= 0 && slash > user) body = body.slice(user + 1);
  const colon = body.indexOf(":");
  if (colon >= 0 && (slash < 0 || colon < slash)) body = body.slice(0, colon) + "/" + body.slice(colon + 1);
  const segments = body.split("/").filter((segment) => segment.length > 0);
  return segments.length >= 3 ? segments.join("/") : null;
}

// The integration tree the lane tool hangs a repo's lanes on, when this host has it:
// <Repo> under the first Code root that holds it.
function integrationTreeOf(repo: string): string | null {
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(repo)) return null;
  for (const root of codeRoots()) {
    const tree = join(root, repo);
    if (existsSync(join(tree, ".git"))) return tree;
  }
  return null;
}

// Whether a source that is not a fleet checkout by where it sits is the very repository the
// lane tool would hang its lane on.  Its name says so;  a fork or a namesake of a fleet repo
// has the same name and is not that repo, and keeps OpenCode's own worktree instead of being
// handed the fleet's lane.  Two identities are compared and nothing else;  when either cannot
// be read, the lane tool's word stands.
async function isTheLaneRepo(app: LaneApp): Promise<boolean> {
  if (app.rooted || app.identity === undefined) return true;
  const tree = integrationTreeOf(app.app);
  if (tree === null) return true;
  const origin = await originOf(tree);
  const identity = origin === null ? null : remoteIdentity(origin);
  return identity === null || identity === app.identity;
}

// The <Repo> and the folder of a lane path under a lanes root, or null when it is not one.
function laneFolderOf(path: string): string[] | null {
  for (const root of lanesRoots()) {
    const parts = componentsUnder(path, root, 2);
    if (parts !== null) return parts;
  }
  return null;
}

type LanePlacement = { kind: "lane" } | { kind: "detach" } | { kind: "refuse"; reason: string };

// How the lane tool refuses an app it does not know, in its own words.
const NOT_OUR_APP = /\\bunknown app\\b|\\bis ambiguous\\b|\\bapp name is empty\\b/;

// What a worktree of this repo should become, by asking the lane tool where the
// lane would go, which changes nothing:  `lane path` answers 0 and the path for a
// repo it serves, 64 for a refusal, and anything else when it could not run.
//
// A refusal that is about the app (unknown, ambiguous or empty) is how a
// third-party repo reads, and such a repo keeps OpenCode's own detached worktree.
// Any other refusal names a repo the lane tool knows but will not make a lane for
// just now (its slug, its seat, its row):  that is a fleet repo, and it is never a
// reason to fall back to a worktree off the lane map.
async function lanePlacement(app: LaneApp | null, slug: string): Promise<LanePlacement> {
  if (app === null) return { kind: "detach" };
  if (!laneShapeOk(app.app, slug)) {
    // A repo the map places (under the Code root or a lanes root, or a fleet repo named by its origin)
    // is never sent off the map because its name would not make a lane folder:  that is a refusal with
    // the command to run.  Only a third-party repo keeps OpenCode's own worktree.
    if (app.rooted || (await isTheLaneRepo(app))) {
      return { kind: "refuse", reason: "the name OpenCode chose (" + slug + ") does not make a lane folder for " + app.app };
    }
    return { kind: "detach" };
  }
  const { code, out } = await runBounded(laneCommand(), ["path", app.app, slug], LANE_PATH_TIMEOUT_MS, laneChildEnv());
  if (code === 0) {
    // The path printed must be this repo's lane.  The lane tool also matches an app
    // by its old prefix or its acronym, and a third-party repo that happens to share
    // one must not be handed another repo's lane;  nor must a fork or a namesake of
    // a fleet repo, which the lane tool names correctly and is not.
    const printed = lastPathLine(out);
    if (printed === null) return { kind: "lane" };
    const parts = laneFolderOf(printed);
    if (parts !== null && parts[0] !== app.app) return { kind: "detach" };
    return { kind: await isTheLaneRepo(app) ? "lane" : "detach" };
  }
  if (code === 64) {
    if (NOT_OUR_APP.test(out)) return { kind: "detach" };
    return { kind: "refuse", reason: "the lane tool refused: " + (firstLine(out) || "exit 64 with no output") };
  }
  return {
    kind: "refuse",
    reason: "the lane tool could not answer (exit " + code + "): " + (firstLine(out) || "no output"),
  };
}

// Create.  A fleet repo gets its lane, made or reused through the seat's lane
// tool;  a third-party repo gets the detached worktree OpenCode asked for, where
// it asked for it;  anything else is refused with the lane command to run instead.
async function fleetWorktreeCreate(input: WorktreeCreateInput): Promise<{ directory: string }> {
  const source = typeof input?.sourceDirectory === "string" ? input.sourceDirectory : "";
  const suggested = typeof input?.directory === "string" ? input.directory : "";
  if (!source || !suggested) {
    throw strategyRefusal("OpenCode asked the lane strategy for a worktree without a source or a destination directory.");
  }
  // The name OpenCode chose is the last component of the destination it suggests,
  // after its own naming and collision handling, and it names the lane.
  const slug = laneSlug(basename(resolve(suggested)), "worktree");
  const found = await laneAppOf(source);
  const placement = await lanePlacement(found, slug);
  const app = found?.app ?? "<app>";
  if (placement.kind === "refuse") {
    throw strategyRefusal(
      "A worktree of this repo belongs in a lane, and the lane tool did not place it (" +
        placement.reason +
        "). Run `~/apps/lane new " +
        app +
        " " +
        slug +
        "` and work in the lane it prints.",
    );
  }
  if (placement.kind === "lane") {
    // A requested starting revision goes through the lane tool's own --base (a branch that exists on
    // origin), so the lane is still the lane tool's and starts where the caller asked;  it is never
    // silently taken from the default branch instead.
    const requested = typeof input.branch === "string" ? input.branch.trim() : "";
    if (requested.startsWith("-")) {
      throw strategyRefusal("OpenCode asked for the worktree at a revision that reads as a git option.");
    }
    const lanePath = await ensureLane(app, slug, requested);
    if (lanePath === null) {
      throw strategyRefusal(
        (requested
          ? "`lane new` did not make a lane from " +
            requested +
            " (a starting branch exists on origin or not at all). "
          : "`lane new` did not make a lane under the lanes root for this repo. ") +
          "Run `~/apps/lane new " +
          app +
          " " +
          slug +
          (requested ? " --base " + requested : "") +
          "`, read what it says, and work in the lane it prints.",
      );
    }
    laneMoveLog("worktree-lane", { repo: app, slug, lane: lanePath });
    return { directory: lanePath };
  }
  // A third-party repo keeps OpenCode's own behaviour:  a detached worktree where
  // OpenCode asked for it, at the revision it named or HEAD.
  // Even a third-party worktree is never put inside the Code root, where nothing new belongs.  Temp is
  // left to OpenCode for a third-party repo:  the lane map lets one be read anywhere.
  const insideCode = underAny(suggested, codeRoots());
  if (insideCode !== null) {
    throw strategyRefusal(
      "OpenCode asked for this worktree inside the Code root (" +
        insideCode +
        "), where no worktree belongs. Keep a third-party checkout outside the Code folder.",
    );
  }
  const ref = typeof input.branch === "string" && input.branch ? input.branch : "HEAD";
  if (ref.startsWith("-")) {
    throw strategyRefusal("OpenCode asked for the worktree at a revision that reads as a git option.");
  }
  const added = await runBounded("git", ["-C", source, "worktree", "add", "--detach", "--", suggested, ref], GIT_WORKTREE_TIMEOUT_MS);
  if (added.code !== 0) {
    throw strategyRefusal("git could not add the worktree: " + (firstLine(added.out) || "exit " + added.code));
  }
  laneMoveLog("worktree-detached", { directory: suggested });
  return { directory: suggested };
}

// List.  The repository root and the lanes of this repo, read off git's own
// worktree list.  Only those, for two reasons:  OpenCode records every entry typed
// "worktree" as this strategy's to remove, and a lane named here is removed
// through the seat check below instead of by the bundled strategy, which would
// take any seat's.  A lane of another seat is named on purpose:  refusing its
// removal here is the protection.
async function fleetWorktreeList(source: string): Promise<WorktreeListEntry[]> {
  if (typeof source !== "string" || !source || source.startsWith("-")) return [];
  const { code, out } = await runBounded("git", ["-C", source, "worktree", "list", "--porcelain"], LANE_PATH_TIMEOUT_MS);
  if (code !== 0) return [];
  const entries: WorktreeListEntry[] = [];
  const roots = lanesRoots();
  let main = true;
  // Porcelain lists the main worktree first, one record per blank-line-separated
  // block;  a prunable record is a directory git no longer has.
  for (const record of out.split("\\n\\n")) {
    const lines = record.split("\\n");
    const head = lines.find((line) => line.startsWith("worktree "));
    if (head === undefined) continue;
    const directory = head.slice("worktree ".length).trim();
    const stale = lines.some((line) => line === "prunable" || line.startsWith("prunable "));
    if (directory && !stale) {
      if (main) entries.push({ directory, type: "root" });
      else if (roots.some((root) => componentsUnder(directory, root, 2) !== null)) {
        entries.push({ directory, type: "worktree" });
      }
    }
    main = false;
  }
  return entries;
}

// The folder prefix of this seat's lanes:  the lane children run as OPENCODE
// (laneChildEnv), whose lane folders are `opencode-<slug>`.
const LANE_SEAT_FOLDER = "opencode-";

// Why a lane under a lanes root is not this seat's to remove, in the strategy's own words:  the
// strategy's remove and the hook's judge refuse the same lane with the same sentence, so a seat
// reads one answer whichever of them answered.
function foreignLaneRefusal(lane: string): string {
  return (
    lane +
    " is not this seat's lane (this seat's lanes are named `" +
    LANE_SEAT_FOLDER +
    "<slug>`), so it is another seat's lane or a review checkout: the seat that made it retires " +
    "it with `~/apps/lane retire <slug>`. Nothing was removed."
  );
}

// Why a worktree_remove may not name the directory it names, or null when it may.  The directory
// is read the way a session_move destination is read, so both judges resolve a path the same way
// and neither has a parser of its own.  Under a lanes root only this seat's own lane folder
// passes, whatever removes it:  the strategy's remove sees only the lanes OpenCode hands it, and a
// lane that already existed when the strategy was registered belongs to OpenCode's bundled git
// strategy, which would take any seat's.  A directory outside every lanes root (OpenCode's own
// worktree root included) is not this judge's to refuse, and a call that names no directory is
// left to OpenCode's own validation.
async function worktreeRemoveRefusal(context: AnyRecord, payload: AnyRecord, sid: string): Promise<string | null> {
  const base = sid ? await sessionDirectoryOf(context, sid) : "";
  const target = sessionMoveTarget(payload, base);
  if (target === "?") return unplacedRefusal();
  if (!target) return null;
  const roots = lanesRoots();
  if (underAny(target, roots) === null) return null;
  const parts = roots.map((root) => componentsUnder(target, root, 2)).find((found) => found !== null) ?? null;
  if (parts !== null && parts[1].startsWith(LANE_SEAT_FOLDER)) return null;
  return foreignLaneRefusal(target);
}

// The tree a lane's removal runs from:  its integration tree when the lane is a
// linked worktree (the folder holding the common git directory), else the common
// directory itself, else the lane.  Read before the lane is gone.
async function worktreeBase(lane: string): Promise<string> {
  const { code, out } = await runBounded(
    "git",
    ["-C", lane, "rev-parse", "--path-format=absolute", "--git-common-dir"],
    LANE_PATH_TIMEOUT_MS,
  );
  if (code === 0) {
    const common = out.trim();
    if (common && isAbsolute(common)) return basename(common) === ".git" ? dirname(common) : common;
  }
  return lane;
}

// The branch a lane has checked out, "" for a detached HEAD or a branch that
// reads as an option.
async function checkedOutBranch(lane: string): Promise<string> {
  const { code, out } = await runBounded(
    "git",
    ["-C", lane, "symbolic-ref", "--quiet", "--short", "HEAD"],
    LANE_PATH_TIMEOUT_MS,
  );
  const branch = code === 0 ? out.trim() : "";
  return branch && !branch.startsWith("-") ? branch : "";
}

// Remove.  Only a lane, only this seat's, and only with git.  `--force` is added
// for a second attempt only when the call asked for it (the tool passes it as "the
// user has confirmed forced removal");  the branch goes with `branch -d` and never
// `-D`, so a branch git keeps is kept;  and nothing is ever removed with rm -rf.
async function fleetWorktreeRemove(input: WorktreeRemoveInput): Promise<void> {
  const asked = typeof input?.directory === "string" ? input.directory.trim() : "";
  if (!asked || asked.startsWith("-")) {
    throw strategyRefusal("OpenCode asked the lane strategy to remove a worktree without naming its directory.");
  }
  const lane = resolve(asked);
  const roots = lanesRoots();
  const onlyLanes =
    "This strategy only removes lanes (a seat's worktrees under a lanes root), and " +
    lane +
    " is not one. Nothing was removed.";
  if (!roots.some((root) => underRoot(lane, root))) throw strategyRefusal(onlyLanes);
  const parts = roots.map((root) => componentsUnder(lane, root, 2)).find((found) => found !== null) ?? null;
  if (parts === null) throw strategyRefusal(onlyLanes);
  if (!parts[1].startsWith(LANE_SEAT_FOLDER)) {
    throw strategyRefusal(foreignLaneRefusal(lane));
  }
  const base = await worktreeBase(lane);
  const branch = await checkedOutBranch(lane);
  let removal = await runBounded("git", ["-C", base, "worktree", "remove", "--", lane], GIT_WORKTREE_TIMEOUT_MS);
  if (removal.code !== 0 && input.force === true) {
    removal = await runBounded("git", ["-C", base, "worktree", "remove", "--force", "--", lane], GIT_WORKTREE_TIMEOUT_MS);
  }
  if (removal.code !== 0) {
    const detail = firstLine(removal.out) || "git exited " + removal.code;
    // OpenCode offers a forced removal only when git says the tree has changes,
    // which is the one refusal force is an answer to.
    const dirty = /contains modified or untracked files|is dirty/i.test(removal.out);
    throw strategyRefusal(
      "git did not remove the lane " +
        lane +
        ": " +
        detail +
        ". Retire a finished lane with `~/apps/lane retire <slug>` from outside it; a forced removal " +
        "discards uncommitted work and is only for a user who confirmed it.",
      dirty && input.force !== true,
    );
  }
  if (branch) {
    const deleted = await runBounded("git", ["-C", base, "branch", "-d", "--", branch], LANE_PATH_TIMEOUT_MS);
    if (deleted.code !== 0) laneMoveLog("lane-removed-branch-kept", { lane, branch, detail: firstLine(deleted.out) });
  }
  laneMoveLog("lane-removed", { lane, branch });
}

// Whether an outcome under a process-wide slot was already logged by any copy of
// the plugin, and a note that it was:  every copy reaches the same outcome, and
// each is worth one line, not one per copy.
function outcomeLogged(slot: symbol, outcome: string): boolean {
  const slots = sharedSlots();
  const seen = (slots[slot] as Record<string, boolean> | undefined) ?? {};
  if (seen[outcome]) return true;
  seen[outcome] = true;
  slots[slot] = seen;
  return false;
}

// The three operations OpenCode calls a strategy for.
type WorktreeStrategy = {
  id: string;
  create: typeof fleetWorktreeCreate;
  remove: typeof fleetWorktreeRemove;
  list: typeof fleetWorktreeList;
};

// Register the strategy for this copy.  OpenCode selects the strategy that
// registered last, so every copy's registration simply re-selects it.  The answer
// is awaited, and bounded so a registration that hangs cannot hold setup, because
// a worktree_create the hook allows must find the strategy already in place;  a
// missing API, a rejection or a hang is logged and reads false.
async function registerWorktreeStrategy(context: AnyRecord): Promise<boolean> {
  worktreeStrategyReady = false;
  const worktree = context.worktree as AnyRecord | undefined;
  if (typeof worktree?.transform !== "function") {
    if (!outcomeLogged(STRATEGY_SLOT, "unsupported")) {
      laneMoveLog("worktree-strategy", { registered: false, reason: "this OpenCode build exposes no worktree strategy API" });
    }
    return false;
  }
  try {
    const transform = worktree.transform as (edit: (editor: { add: (strategy: WorktreeStrategy) => unknown }) => unknown) => unknown;
    const registered = transform((editor) =>
      editor.add({
        id: WORKTREE_STRATEGY_ID,
        create: fleetWorktreeCreate,
        remove: fleetWorktreeRemove,
        list: fleetWorktreeList,
      }),
    ) as unknown;
    if (registered !== null && typeof registered === "object" && typeof (registered as AnyRecord).then === "function") {
      const settled = Promise.resolve(registered).then(
        () => "settled",
        () => "rejected",
      );
      const outcome = await Promise.race([settled, sleep(LANE_MOVE_HANDLE_TIMEOUT_MS).then(() => "timeout")]);
      if (outcome === "rejected") {
        if (!outcomeLogged(STRATEGY_SLOT, "failed")) {
          laneMoveLog("worktree-strategy", { registered: false, reason: "the registration was rejected" });
        }
        return false;
      }
      if (outcome === "timeout") {
        // Not in place when setup went on, so this copy refuses worktree_create;
        // a registration that lands late is still honoured from then on.
        void settled.then((late) => {
          if (late === "settled") worktreeStrategyReady = true;
        });
        if (!outcomeLogged(STRATEGY_SLOT, "timeout")) {
          laneMoveLog("worktree-strategy", { registered: false, reason: "the registration did not settle in time" });
        }
        return false;
      }
    }
    worktreeStrategyReady = true;
    if (!outcomeLogged(STRATEGY_SLOT, "registered")) laneMoveLog("worktree-strategy", { registered: true });
    return true;
  } catch (error) {
    worktreeStrategyReady = false;
    if (!outcomeLogged(STRATEGY_SLOT, "failed")) {
      laneMoveLog("worktree-strategy", {
        registered: false,
        error: error instanceof Error ? error.message : String(error),
      });
    }
    return false;
  }
}

// ---------------------------------------------------------------------------
// The off-map notice.
// ---------------------------------------------------------------------------

// What a session off the lane map is told, once, in the model call itself.  Before every
// model call OpenCode asks the plugins' `context` hooks, and the event each hook gets
// carries the system parts that call is about to send, so one short text part is pushed
// onto them:  what the session's directory is, that reads there are fine, and the lane
// command to run instead.  It is pushed for a session whose directory is the Code root, an
// integration tree or inside one — once per session for as long as it stays in the same
// directory, again when its directory changes while still in the Code tree, and afresh
// when it comes back after leaving — and never for the lanes root (the designed start
// folder), a lane or anything else.
//
// Two facts about the hook shape what follows.  Every copy of the plugin registers it,
// because a copy reads the sessions it serves, so the marks live in one place per process
// and exactly one copy pushes.  And OpenCode runs the hooks one after another on the same
// event and does not catch what one throws:  a fault here would fail the model call, so
// the callback never throws — an event without a session or without a system array, a
// session that cannot be read, or any fault pushes nothing and is logged.
const NOTICE_STATE_SLOT = Symbol.for("fleet-lane-guard.off-map-notice.state");

type NoticeState = {
  told: Map<string, string>; // the Code-tree directory each session was last told about
  // The directory read for one model call's event:  every copy's hook gets that same
  // event object, so the first copy's read answers the rest, and the next call, which is
  // a new event, reads again.  Weak, so a finished call's event takes nothing with it.
  readFor: WeakMap<object, string>;
};

function noticeState(): NoticeState {
  const slots = sharedSlots();
  let state = slots[NOTICE_STATE_SLOT] as NoticeState | undefined;
  if (state === undefined) {
    state = { told: new Map(), readFor: new WeakMap() };
    slots[NOTICE_STATE_SLOT] = state;
  }
  return state;
}

// A Map kept to the mover's session ceiling, the oldest entry the first to go.
function forgetOldestIn<K>(map: Map<K, unknown>): void {
  while (map.size > LANE_MOVE_SESSIONS) {
    const oldest = map.keys().next().value as K | undefined;
    if (oldest === undefined) break;
    map.delete(oldest);
  }
}

function inCodeTree(directory: string): boolean {
  const roots = codeRoots();
  return roots.length > 0 && underAny(directory, roots) !== null;
}

// The integration tree a directory is or is inside, as "<Repo>":  null when it is
// the Code root itself or anywhere else.
function codeTreeRepo(directory: string): string | null {
  if (typeof directory !== "string" || !directory) return null;
  for (const root of codeRoots()) {
    for (const spelling of [resolve(directory), realOf(directory)]) {
      for (const under of [resolve(root), realOf(root)]) {
        const below = relative(under, spelling);
        if (!below || below === ".." || below.startsWith(".." + sep) || isAbsolute(below)) continue;
        return below.split(sep)[0];
      }
    }
  }
  return null;
}

function offMapNotice(directory: string): string {
  const repo = codeTreeRepo(directory);
  const what =
    repo === null
      ? directory + " is the Code root, which holds the integration trees; none of them is ever edited"
      : directory + " is an integration tree: it mirrors origin's main and is never edited";
  return (
    what +
    ". Reads there are fine; to change anything, run `~/apps/lane new " +
    (repo ?? "<app>") +
    " <slug>` (the repo folder name and a short lowercase kebab slug) and do the work in the lane it " +
    "prints."
  );
}

// The `context` hook's callback:  read where the session is and, when that is off the lane
// map and the session has not been told about it, push the notice onto the event's system
// parts.  Never throws:  OpenCode does not catch what a hook throws, and the model call
// would fail.
async function contextNotice(context: AnyRecord, event: AnyRecord): Promise<void> {
  let sid = "";
  try {
    sid = typeof event?.sessionID === "string" ? event.sessionID : "";
    // No session to read, or no system array to push onto (an event of another shape):
    // there is nothing this can say.
    if (!sid || !Array.isArray(event.system)) return;
    const state = noticeState();
    let directory = state.readFor.get(event);
    if (directory === undefined) {
      directory = await sessionDirectoryOf(context, sid);
      state.readFor.set(event, directory);
    }
    if (!inCodeTree(directory)) {
      // Not in the Code tree:  nothing to say now, and the mark goes, so a session
      // that comes back is told afresh.
      state.told.delete(sid);
      return;
    }
    if (state.told.get(sid) === directory) return;
    event.system.push({ type: "text", text: offMapNotice(directory) });
    state.told.set(sid, directory);
    forgetOldestIn(state.told);
    laneMoveLog("notice-pushed", { session: sid, directory });
  } catch (error) {
    // Push nothing:  a callback that throws would fail the model call;  this one logs.
    laneMoveLog("notice", { session: sid, error: error instanceof Error ? error.message : String(error) });
  }
}

// Register the context hook for this copy, so a session off the lane map is told where it
// is before its next model call.  The hook is a later API than the guard:  a build without
// it gets the notice's "supported: false" line once per process and nothing else, and a
// registration that fails is logged the same way, never thrown.
function startOffMapNotice(ctx: AnyRecord): void {
  const session = ctx.session as AnyRecord | undefined;
  const failed = (detail: Record<string, unknown>) => {
    if (!outcomeLogged(NOTICE_SLOT, "failed")) laneMoveLog("notice", { supported: false, ...detail });
  };
  try {
    if (typeof session?.hook !== "function") {
      if (!outcomeLogged(NOTICE_SLOT, "unsupported")) {
        laneMoveLog("notice", { supported: false, reason: "this OpenCode build exposes no session.hook for the context event" });
      }
      return;
    }
    const registered = session.hook("context", (event: unknown) => contextNotice(ctx, event as AnyRecord)) as unknown;
    const registeredOnce = () => {
      if (!outcomeLogged(NOTICE_SLOT, "registered")) laneMoveLog("notice", { supported: true });
    };
    if (registered !== null && typeof registered === "object" && typeof (registered as AnyRecord).then === "function") {
      Promise.resolve(registered).then(
        registeredOnce,
        (error: unknown) => failed({ error: error instanceof Error ? error.message : String(error) }),
      );
    } else {
      registeredOnce();
    }
  } catch (error) {
    failed({ error: error instanceof Error ? error.message : String(error) });
  }
}

// The V2 registration.  V2 has no permission.ask plugin hook: tool execute.before is the
// documented place to reject a call, and a throw there is the rejection (OpenCode surfaces the
// error to the model and does not run the tool).  The runner above is the V1 runner unchanged,
// so both paths reason about a command identically.  A guard that cannot answer is a denial.
export default Plugin.define({
  id: "fleet-lane-guard",
  async setup(ctx) {
    // The V2 setup context carries the session directory under `location`; other shapes expose
    // it directly or not at all.  Reading it unguarded would throw inside setup and leave the
    // guard registered nowhere, so every shape is tolerated and "" is the last resort.
    const context = ctx as unknown as AnyRecord;
    const location = context.location as AnyRecord | undefined;
    const fallbackCwd =
      (typeof location?.directory === "string" && location.directory) ||
      (typeof context.directory === "string" && context.directory) ||
      "";
    // The lane mover is independent of the guard:  a build without the session API, or a
    // mover that cannot start, must not stop the guard from registering.
    void startLaneMove(context);
    // The off-map notice is its own hook (the `context` event before each model call), and
    // is just as independent:  a build without the hook logs that once and carries on.
    void startOffMapNotice(context);
    // The worktree strategy is in place before the hook answers anything, so a worktree_create
    // the hook allows finds it registered.  A build without the API, or a registration that
    // fails, is logged and leaves the hook refusing worktree_create with the lane command.
    await registerWorktreeStrategy(context);
    await ctx.tool.hook("execute.before", async (event) => {
      // The live V2 build delivers the tool arguments under `input`;  `args` is the other name
      // the SDK has used, so both are read and the command is never missed because of the key.
      const record = event as unknown as AnyRecord;
      const payload = record.input ?? record.args;
      const tool = typeof record.tool === "string" ? record.tool : "";
      let command: string | null;
      try {
        command = commandFrom(payload);
      } catch {
        throw new Error("OpenCode command input could not be read");
      }
      if (command) {
        // A command is the guard's to judge, whatever the tool:  under the tool's real name
        // when that name says shell, and under `Bash` for every other tool, because the guard
        // reads a name without a shell hint as "not a shell call" and would skip it.
        const shellTool = shellToolName(tool);
        let reason: string | null;
        try {
          reason = shellTool
            ? await runGuard(command, cwdFrom(payload, fallbackCwd), shellTool)
            : await runGuard(command, cwdFrom(payload, fallbackCwd));
        } catch (error) {
          throw new Error(error instanceof Error ? error.message : String(error));
        }
        if (reason) throw new Error(reason);
        return;
      }
      // No command:  this is one of OpenCode's own tools, and it is judged by its effective
      // tool id.  The input was already walked and bounded by the read above.
      const args = (payload ?? {}) as AnyRecord;
      const builtin = builtinTool(tool);
      if (builtin === "worktree_create") {
        // Allowed while the strategy places the worktree in a lane;  refused with the lane
        // command while it is not, because OpenCode's own worktree lands off the lane map.
        if (!worktreeStrategyReady) throw new Error(worktreeCreateRefusal());
      } else if (builtin === "session_move") {
        // The session being moved is the one the call names, else the one that called.
        const named = typeof args.sessionID === "string" && args.sessionID ? args.sessionID : "";
        const sid = named || (typeof record.sessionID === "string" ? record.sessionID : "");
        let refusal: string | null = null;
        try {
          refusal = await sessionMoveRefusal(context, args, sid);
        } catch (error) {
          // A judge that breaks is not a reason to strand a session:  the call goes on
          // and the fault is in the seat's log.
          laneMoveLog("session-move", { session: sid, error: error instanceof Error ? error.message : String(error) });
        }
        if (refusal) throw new Error(refusal);
      } else if (builtin === "worktree_remove") {
        // The directory is judged here and not only in the strategy's remove:  OpenCode hands
        // that strategy the lanes it made, and a lane that already existed when the strategy
        // was registered is removed by OpenCode's bundled git strategy, which takes any seat's.
        const sid = typeof record.sessionID === "string" ? record.sessionID : "";
        // A judge that faults is a refusal here and never an allow:  this call removes a
        // worktree, and a throw from this hook is the deny path.
        const refusal = await worktreeRemoveRefusal(context, args, sid);
        if (refusal) throw new Error(refusal);
      }
      // Every other tool without a command is not this plugin's to judge.
    });
  },
});
"""


def muse_owner_actions(paths: Paths) -> list:
    """What the OWNER still has to do after `apply tools`.  This tool never runs these commands and never edits
    Muse's config, so it can only say them."""
    return [
        f"muse plugins install {shlex.quote(paths.muse_bundle)} --scope user",
        f"muse plugins approve {MUSE_PLUGIN_ID}",
        "start a new Muse Code session",
    ]


def seat_prefix(seat: str) -> str:
    """The `env` prefix that gives a hook process a seat.

    A platform whose runtime has no settings env block cannot hand the seat to the hook process the way
    Claude Code does,  so the seat travels in the hook command itself (Z Code).  The command is a shell
    string there,  so the shell that runs it reads the prefix.

    The seat the session already declares wins:  a launcher's assignment,  then an ambient AGENT_SEAT,  then
    the chat tag,  and only a session that declares none of them gets the platform default.  The prefix
    never overrides a session's own seat,  so a Z Code session that runs for another seat stays that seat.
    The guard reads AGENT_LAUNCH_SEAT before AGENT_SEAT,  so a launched session keeps its seat either way.
    """
    return (
        'env AGENT_SEAT="${AGENT_LAUNCH_SEAT:-${AGENT_SEAT:-${AGENT_TAG:-' + seat + '}}}"'
    )


def hook_command(paths: Paths, fmt: str, seat: str = "") -> str:
    """The exact string written into a platform config."""
    command = f"{shlex.quote(paths.hook_shim)} --format {fmt}"
    return f"{seat_prefix(seat)} {command}" if seat else command


def render_minimax_hook_shim(*, volume: str | None = None) -> str:
    """MM owns its adapter.  No shell prefilter: native file paths need Python too.  `volume` is the host's volume,
    baked into the shim as the default for a hook process that inherits no environment (see render_hook_shim)."""
    return render_hook_shim(
        GuardFacts(),
        module=f"{PACKAGE}.minimax_guard_hook",
        purpose=("# MiniMax shell and file guards.  No seat is assigned or overwritten here.",),
        volume=volume,
    )


def render_claude_file_hook_shim(*, volume: str | None = None) -> str:
    """Claude Code's file guard.  No shell prefilter:  every file path needs Python.  `volume` as for
    render_hook_shim."""
    return render_hook_shim(
        GuardFacts(),
        module=f"{PACKAGE}.claude_file_guard_hook",
        purpose=(
            "# Claude Code file guard (Read, Write, Edit, MultiEdit, NotebookEdit) from THIS directory's copy of",
            "# fleet_lanes, never from the caller's working directory (-I).  It allows on any internal error, so",
            "# `install_tools verify claude` is the proof that it denies.",
        ),
        volume=volume,
    )


def claude_file_hook_command(paths: Paths) -> str:
    """The exact string written into the Claude file-guard group.  It takes no --format:  the deny is Claude's."""
    return shlex.quote(paths.claude_file_shim)


def fleet_hook_command(paths: Paths, fmt: str) -> str:
    """The fleet hook (lane guard plus secret guard) as a command string."""
    return f"{shlex.quote(paths.fleet_shim)} --format {fmt}"


def is_ours(command: object) -> bool:
    return isinstance(command, str) and bool(_OURS_RE.search(command))


def is_claude_file_hook(command: object) -> bool:
    """The Claude file-guard command.  It is kept out of is_ours, so the shell entry's merge never sees it."""
    return isinstance(command, str) and bool(_CLAUDE_FILE_RE.search(command))


# --------------------------------------------------------------------------- the stable dir


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tree_digest(files: Mapping[str, bytes]) -> str:
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(rel.encode("utf-8") + b"\0" + _sha256(files[rel]).encode("ascii") + b"\n")
    return h.hexdigest()


def _package_version(init_text: str) -> str:
    m = re.search(r"""^__version__\s*=\s*['"]([^'"]+)['"]""", init_text, re.MULTILINE)
    return m.group(1) if m else "unknown"


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _top_level_indent(text: str) -> str:
    """The indentation of the registry's top-level keys, so a nested key is never the one replaced."""
    match = re.search(r"^\{[\r\n]+([ \t]*)", text)
    return match.group(1) if match else ""


def _replace_registry_root(text: str, key: str, value: str) -> str:
    """One top-level root value in the registry text, replaced in place.

    The value is replaced in the text and not in a re-serialized copy, so every other byte of the registry
    (the apps, the seats, the formatting) stays exactly as the source has it.  A registry with no such key
    at the top level is rewritten from its parsed shape instead, so an install never loses a root.
    """
    indent = _top_level_indent(text)
    pattern = re.compile(
        rf'^({re.escape(indent)}"{re.escape(key)}"[ \t]*:[ \t]*)"(?:[^"\\]|\\.)*"',
        re.MULTILINE,
    )
    match = pattern.search(text)
    if not match:
        data = json.loads(text)
        data[key] = value
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    # the value sits between the quote that opens it and the quote that closes it
    return text[: match.end(1) + 1] + json.dumps(value)[1:-1] + text[match.end() - 1 :]


def _registry_for_host(reg_bytes: bytes, home: str, env: dict[str, str] | None = None) -> bytes:
    """The registry with this host's roots, and every other byte as the source has it.

    The source registry names the roots of the machine it was written on, so the copy installed on a server
    host would point the disk janitor (scripts/disk-janitor.sh reads codeRoot) at a path that is not there.
    Only the two root values change:  the apps, the seats and the formatting stay byte for byte as the
    source has them, because the source is the record of the fleet's shape.  The repository's own
    fleet-apps.json is never rewritten:  it is the Mac's record, and the Mac's roots are the ones it names.
    """
    env = dict(os.environ if env is None else env)
    text = reg_bytes.decode("utf-8")
    for key, value in (
        ("codeRoot", host_code_root(home, env)),
        ("appsRoot", host_apps_root(home, env)),
    ):
        text = _replace_registry_root(text, key, value)
    return text.encode("utf-8")


def build_files(src: Source, paths: Paths) -> dict[str, bytes]:
    """Relative path (under the stable dir) to bytes, VERSION included.  Raises Refused when the
    source is not a usable package."""
    pkg = os.path.join(src.scripts_dir, PACKAGE)
    if not os.path.isdir(pkg):
        raise Refused(f"source has no {PACKAGE}/ directory: {src.scripts_dir}")
    names = sorted(
        n for n in os.listdir(pkg) if n.endswith(".py") and os.path.isfile(os.path.join(pkg, n))
    )
    missing = [m for m in REQUIRED_MODULES if m not in names]
    if missing:
        raise Refused(f"source {PACKAGE}/ lacks required modules: {', '.join(missing)}")
    try:
        reg_bytes = _read_bytes(src.registry)
        reg = json.loads(reg_bytes.decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"registry {src.registry} is unreadable: {exc}")
    if (
        not isinstance(reg, dict)
        or not isinstance(reg.get("apps"), list)
        or not isinstance(reg.get("seats"), list)
    ):
        raise Refused(f"registry {src.registry} needs top-level 'apps' and 'seats' lists")
    files: dict[str, bytes] = {f"{PACKAGE}/{n}": _read_bytes(os.path.join(pkg, n)) for n in names}
    # The rule templates are data the package reads at runtime:  install_rules looks for them beside
    # install_rules.py, so an installed copy that leaves them behind cannot keep a seat's Lane Map rule
    # current at all.  They travel under the name the package expects.
    rules_dir = os.path.join(pkg, RULES_DIRNAME)
    if os.path.isdir(rules_dir):
        for n in sorted(os.listdir(rules_dir)):
            rule = os.path.join(rules_dir, n)
            if os.path.isfile(rule):
                files[f"{PACKAGE}/{RULES_DIRNAME}/{n}"] = _read_bytes(rule)
    # The placement rows are data the guard reads beside its module, and the shim runs from the stable dir, so its PATH
    # link does not depend on a checkout.  `apply tools` writes both and, when the home has `.local/bin`, links the shim
    # there as `git` (see USER_BIN_REL); a host without that folder, or one that passes --no-git-shim-link, gets no link.
    # A source from before these existed still installs:  no rows reads as no exceptions, and no shim links nothing.
    for dest, src_path in (
        (f"{PACKAGE}/{EXCEPTIONS_FILE}", os.path.join(pkg, EXCEPTIONS_FILE)),
        (GIT_SHIM_FILE, os.path.join(pkg, *GIT_SHIM_FILE.split("/"))),
    ):
        if os.path.isfile(src_path):
            files[dest] = _read_bytes(src_path)
    files[REGISTRY_NAME] = _registry_for_host(reg_bytes, paths.home)
    facts = read_guard_facts(src.scripts_dir)
    files[HOOK_NAME] = render_hook_shim(facts).encode("utf-8")
    files[FLEET_HOOK_NAME] = render_fleet_hook_shim(facts).encode("utf-8")
    files[MINIMAX_HOOK_NAME] = render_minimax_hook_shim().encode("utf-8")
    files[CLAUDE_FILE_HOOK_NAME] = render_claude_file_hook_shim().encode("utf-8")
    secret_src = os.path.join(src.scripts_dir, *SECRET_GUARD_SOURCE)
    try:
        files[f"{PACKAGE}/{SECRET_GUARD_MODULE}"] = _read_bytes(secret_src)
    except OSError as exc:
        raise Refused(f"source lacks the secret guard {secret_src}: {exc.strerror or exc}")
    files[CLUTCH_HOOKS_FILE] = render_clutch_hooks(paths.stable).encode("utf-8")
    files[MUSE_SEAT_NAME] = render_muse_seat().encode("utf-8")
    files[MUSE_MANIFEST] = render_muse_manifest(paths.stable).encode("utf-8")
    files[MUSE_WRAPPER] = render_muse_wrapper(paths.stable, facts).encode("utf-8")
    files[OPENCODE_PLUGIN_FILE] = render_opencode_plugin().encode("utf-8")
    init_text = files[f"{PACKAGE}/__init__.py"].decode("utf-8", "replace")
    version = (
        f"sha={src.sha}\npackage={_package_version(init_text)}\nfiles={len(files)}\n"
        f"tree={tree_digest(files)}\n"
    )
    files[VERSION_NAME] = version.encode("utf-8")
    return files


def file_mode(rel: str) -> int:
    return (
        0o755
        if rel
        in (
            HOOK_NAME,
            FLEET_HOOK_NAME,
            MINIMAX_HOOK_NAME,
            CLAUDE_FILE_HOOK_NAME,
            MUSE_SEAT_NAME,
            MUSE_WRAPPER,
            GIT_SHIM_FILE,
        )
        else 0o644
    )


def read_tree(root: str) -> dict[str, bytes]:
    """Every file under `root` except __pycache__, as relative path to bytes."""
    out: dict[str, bytes] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for fn in sorted(filenames):
            full = os.path.join(dirpath, fn)
            if os.path.islink(full) or fn == ".DS_Store":
                continue
            out[os.path.relpath(full, root).replace(os.sep, "/")] = _read_bytes(full)
    return out


_TREE_RE = re.compile(r"^[0-9a-f]{64}$")
_PKG_FILE_RE = re.compile(re.escape(PACKAGE) + r"/[^/]+\.py")
_PKG_RULES_RE = re.compile(re.escape(PACKAGE) + "/" + re.escape(RULES_DIRNAME) + r"/[^/]+")
_TOP_FILES = (
    VERSION_NAME,
    REGISTRY_NAME,
    HOOK_NAME,
    FLEET_HOOK_NAME,
    MINIMAX_HOOK_NAME,
    CLAUDE_FILE_HOOK_NAME,
    CLUTCH_HOOKS_FILE,
    OPENCODE_PLUGIN_FILE,
    GIT_SHIM_FILE,
    f"{PACKAGE}/{EXCEPTIONS_FILE}",
) + _MUSE_FILES


def _expected_shape(rel: str) -> bool:
    """A path this tool could have written into a stable dir (in this or an earlier version)."""
    return (
        rel in _TOP_FILES
        or _PKG_FILE_RE.fullmatch(rel) is not None
        or _PKG_RULES_RE.fullmatch(rel) is not None
    )


def scan_stable(root: str) -> tuple[dict[str, bytes], list[str]]:
    """(the files of the stable dir that this tool writes, as relative path to bytes; every other entry as a
    relative path).  Unlike `read_tree` this sees EVERYTHING that an atomic replace would delete: symlinks,
    other directories (their files, or `dir/` when empty), special files.  Only files of a shape this tool
    writes are read, so a foreign file is never opened.  `fleet_lanes/__pycache__` and `.DS_Store` are
    not reported."""
    files: dict[str, bytes] = {}
    extras: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        reld = os.path.relpath(dirpath, root).replace(os.sep, "/")
        reld = "" if reld == "." else reld
        walk: list[str] = []
        for d in sorted(dirnames):
            rel = f"{reld}/{d}" if reld else d
            if os.path.islink(os.path.join(dirpath, d)):
                extras.append(rel)
            elif d == "__pycache__" and reld == PACKAGE:
                continue
            else:
                walk.append(d)
        dirnames[:] = walk
        if (
            reld not in ("", PACKAGE)
            and not walk
            and not [f for f in filenames if f != ".DS_Store"]
        ):
            extras.append(reld + "/")
        for fn in sorted(filenames):
            if fn == ".DS_Store":
                continue
            rel = f"{reld}/{fn}" if reld else fn
            if rel == OPENCODE_LEGACY_PLUGIN_FILE:
                continue
            full = os.path.join(dirpath, fn)
            try:
                regular = stat.S_ISREG(os.lstat(full).st_mode)
            except OSError:
                regular = False
            if regular and _expected_shape(rel):
                files[rel] = _read_bytes(full)
            else:
                extras.append(rel)
    return files, sorted(extras)


def not_ours(existing: Mapping[str, bytes]) -> str | None:
    """Why a non-empty stable dir cannot be one this tool wrote, or None when it can.  A VERSION file alone
    proves nothing: many projects have one.  It must carry the sha= and tree= lines this tool writes, and the
    hook shim next to it must carry this tool's generated mark."""
    raw = existing.get(VERSION_NAME)
    if raw is None:
        return f"it has no {VERSION_NAME}"
    ver = parse_version(raw.decode("utf-8", "replace"))
    if not ver.get("sha"):
        return f"its {VERSION_NAME} has no sha= line"
    if not _TREE_RE.match(ver.get("tree", "")):
        return f"its {VERSION_NAME} has no tree= digest"
    shim = existing.get(HOOK_NAME)
    if shim is None:
        return f"it has no {HOOK_NAME}"
    if GENERATED_MARK.encode() not in shim[:400]:
        return f"its {HOOK_NAME} was not generated by this tool"
    return None


def _is_within(child: str, root: str) -> bool:
    """`child` is `root` or lies below it (both already resolved)."""
    return child == root or child.startswith(root.rstrip(os.sep) + os.sep)


def parse_version(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _write_tree(root: str, files: Mapping[str, bytes]) -> None:
    for rel, data in files.items():
        full = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(full, file_mode(rel))
    for dirpath, _dirs, _files in os.walk(root):
        os.chmod(dirpath, 0o755)


def _fsync_dir(path: str) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write(path: str, data: bytes, mode: int) -> None:
    """Temp file in the same directory, fsync, chmod, os.replace.  The temp file is removed on any failure."""
    directory = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".lane-guard-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(directory)


def describe_foreign(path: str) -> str:
    if os.path.islink(path):
        return f"a symlink to {os.readlink(path)}"
    return "a directory" if os.path.isdir(path) else "a file this tool did not write"


def _is_generated(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            return GENERATED_MARK.encode() in fh.read(400)
    except OSError:
        return False


# --------------------------------------------------------------------------- the git shim link


def _is_our_git_shim_target(target: str, paths: Paths) -> bool:
    """Whether `target` (a symlink's destination, already joined onto the link's folder) is a git shim of ours:  this
    install's, or a `shims/git` under a stable directory of ours (named `lane-tools`, or `lane-tools` with a suffix such
    as `.old`, which is what an earlier stable dir was called).  A link to anything else, the system git included,
    belongs to someone else.  The stable directory's name is what makes it ours, the same rule `_fleet_opencode_path`
    keeps for the plugin directory."""
    if os.path.normpath(target) == os.path.normpath(paths.git_shim):
        return True
    parts = [part for part in target.replace("\\", "/").split("/") if part not in ("", ".")]
    return len(parts) >= 3 and parts[-2:] == ["shims", "git"] and parts[-3].split(".", 1)[0] == STABLE_DIRNAME


GIT_LINK_ABSENT = "absent"  # <home>/.local/bin is not there, so nothing is linked on this account
GIT_LINK_NOSHIP = "noship"  # the source ships no fleet_lanes/shims/git, so there is nothing to link
GIT_LINK_NEW = "new"  # nothing is at the link path; `apply tools` makes the link
GIT_LINK_SAME = "same"  # our symlink, resolving to this install's shim
GIT_LINK_STALE = "stale"  # our symlink resolving elsewhere (a previous stable dir, or a target that is gone)
GIT_LINK_FOREIGN = "foreign"  # a file, a folder or a symlink that is not ours:  refused and left alone


def git_shim_link_state(paths: Paths) -> tuple[str, str]:
    """(state, detail) of the git shim link `<home>/.local/bin/git`, as `plan tools` reports it and `apply tools` treats it.

    absent    `<home>/.local/bin` is not there, so nothing is linked on this account (that folder is what puts a link
              on PATH, and this tool never creates a PATH folder)
    new       nothing is at the link path; `apply tools` makes the link
    same      our symlink, resolving to this install's shim; nothing to do
    stale     our symlink resolving elsewhere (a previous stable dir, or a target that is gone); `apply tools` replaces it
    foreign   a file, a folder or a symlink that is not ours; `plan` REFUSES it and `apply` leaves it alone

    `detail` says what sits there for `stale` and `foreign` and why for `absent`; it is empty otherwise.
    """
    link = paths.git_shim_link
    if not os.path.isdir(paths.local_bin):
        return GIT_LINK_ABSENT, f"{paths.local_bin} does not exist"
    if not os.path.lexists(link):
        return GIT_LINK_NEW, ""
    if os.path.islink(link):
        target = os.path.normpath(os.path.join(os.path.dirname(link), os.readlink(link)))
        if os.path.realpath(link) == os.path.realpath(paths.git_shim):
            return GIT_LINK_SAME, ""
        if _is_our_git_shim_target(target, paths):
            return GIT_LINK_STALE, f"a symlink of ours to {target}"
        return GIT_LINK_FOREIGN, f"a symlink to {target}"
    return GIT_LINK_FOREIGN, describe_foreign(link)


def _link_git_shim(paths: Paths, state: str, detail: str = "") -> str:
    """Make or replace `<home>/.local/bin/git` for the states `new` and `stale`.  Returns the note `apply tools` adds to
    its result.  The link is built under a temporary name and renamed over the path, so a `stale` link is never missing
    for a moment, and the path is looked at once more just before the rename:  a `git` that appeared there since the
    plan, and is not ours, is left alone.  A link that cannot be made is reported and does not fail the install:  the
    stable copy is in place, and `verify tools` WARNs that the shim is not on PATH."""
    link, target = paths.git_shim_link, paths.git_shim
    try:
        if not os.path.isdir(paths.local_bin):
            return f"; no git shim link: {paths.local_bin} does not exist"
        temporary = tempfile.mktemp(prefix=".git.lane-guard-", dir=paths.local_bin)
        os.symlink(target, temporary)  # EEXIST when the name is taken:  nothing of anyone's is ever written through it
        try:
            now, _detail = git_shim_link_state(paths)
            if now not in (GIT_LINK_NEW, GIT_LINK_STALE, GIT_LINK_SAME):
                return f"; git shim link NOT written: {link} is now {describe_foreign(link)}, left alone"
            if now == GIT_LINK_SAME:
                return ""  # someone made this very link since the plan; nothing is left to do
            os.replace(temporary, link)
        finally:
            if os.path.lexists(temporary):
                os.unlink(temporary)
        _fsync_dir(paths.local_bin)
    except OSError as exc:
        return f"; git shim link NOT written: {link}: {type(exc).__name__}: {exc}"
    made = f"; git shim link {link} -> {target}"
    return made + (f" (replaced {detail})" if state == GIT_LINK_STALE and detail else "")


def _git_shim_link_note(paths: Paths, plan: ToolsPlan, *, enabled: bool = True) -> str:
    """What `apply tools` does about the git shim link, as the note it adds to its result."""
    state = plan.git_link_state
    if not enabled:
        return "; git shim link skipped (--no-git-shim-link)"
    if state == GIT_LINK_ABSENT:
        return f"; no git shim link: {plan.git_link_detail}"
    if state in (GIT_LINK_NOSHIP, GIT_LINK_SAME):
        return ""
    if state == GIT_LINK_FOREIGN:
        return (
            f"; git shim link NOT written: {paths.git_shim_link} is {plan.git_link_detail}, which is not this "
            "tool's link; left alone"
        )
    return _link_git_shim(paths, state, plan.git_link_detail)


def _git_shim_link_check(paths: Paths, *, enabled: bool = True) -> Check | None:
    """Is the git shim on PATH through the link this tool makes?  PASS when `<home>/.local/bin/git` is our symlink to
    the stable shim; WARN, naming the command that makes it, when the link or its folder is missing; FAIL when the `git`
    there is not ours (it is not the shim, and replacing it is not this tool's to do) or when a link of ours resolves to
    nothing.  Whether a shell finds that folder before `/usr/bin` is another question, which `lane ls --shim-reach`
    answers:  this row is about the link.  None when the stable copy ships no git shim:  there is nothing to link, so
    there is nothing to report."""
    target, name = "tools", "git shim link"
    link, shim = paths.git_shim_link, paths.git_shim
    if not enabled:
        return Check(
            target, name, "SKIP", "not checked: --no-git-shim-link was given, so this host keeps the git shim off PATH"
        )
    if not os.path.isfile(shim):
        return None
    if not os.path.isdir(paths.local_bin):
        return Check(
            target,
            name,
            "WARN",
            f"{paths.local_bin} does not exist, so the git shim is linked nowhere on this account; create that folder "
            f"and run `apply tools`, or link {shim} by hand from a folder that is on PATH (README, Git shim)",
        )
    state, detail = git_shim_link_state(paths)
    if state == GIT_LINK_SAME:
        return Check(
            target,
            name,
            "PASS",
            f"{link} is this tool's symlink to {shim}; whether a shell finds it before /usr/bin/git is what "
            "`lane ls --shim-reach` reports",
        )
    if state == GIT_LINK_NEW:
        return Check(
            target,
            name,
            "WARN",
            f"{link} is missing, so the git shim is not on PATH through this installer; run `apply tools`",
        )
    if state == GIT_LINK_STALE:
        return Check(
            target,
            name,
            "FAIL",
            f"{link} is {detail}, which is not this install's shim, so `git` on PATH leads nowhere; run `apply tools` "
            "to replace it",
        )
    return Check(
        target,
        name,
        "FAIL",
        f"{link} is {detail}, which is not this tool's link; it is left alone and the git shim is not on PATH "
        "through it.  Move that file aside and run `apply tools`, or pass --no-git-shim-link to keep it",
    )


@dataclass
class FileStatus:
    rel: str
    status: str  # new, changed, same, stale


@dataclass
class ToolsPlan:
    stable: str
    state: str  # missing, current, stale, foreign
    files: list[FileStatus]
    version_text: str
    hook_shim_text: str
    lane_shim_text: str | None  # None when the source has no lane.py
    lane_shim_state: str  # new, changed, same, skipped, stale, foreign
    sha: str
    problems: list[str] = field(default_factory=list)
    lane_detail: str = ""  # for a foreign lane shim: what is at the path instead
    warnings: list[str] = field(
        default_factory=list
    )  # a prefilter or tool filter that could not be generated
    facts: GuardFacts = field(default_factory=GuardFacts)
    seat_shim_text: str = ""
    muse_manifest_text: str = ""
    muse_wrapper_text: str = ""
    git_link_state: str = GIT_LINK_ABSENT  # the states of git_shim_link_state, plus noship
    git_link_detail: str = ""  # what sits at the link path, or why nothing can be linked there


def _stable_location_problems(src: Source, paths: Paths) -> list[str]:
    """The stable dir is replaced wholesale, so it must not hold anything the run still needs."""
    stable = os.path.realpath(paths.stable)
    out: list[str] = []
    for label, p in (("source", src.scripts_dir), ("registry", src.registry), ("home", paths.home)):
        if _is_within(os.path.realpath(p), stable):
            out.append(
                f"{paths.stable} would hold the {label} ({p}); replacing it would delete the {label}"
            )
    return out


def plan_tools(src: Source, paths: Paths, *, replace_extra: bool = False) -> ToolsPlan:
    """Read-only: what `apply tools` would do.  A stable dir that is not empty must be one this tool wrote
    (`not_ours`) and may hold only files of a shape this tool writes, unless `replace_extra`, which waives
    only that second rule: an unrelated directory is never replaced."""
    files = build_files(src, paths)
    problems: list[str] = []
    state = "missing"
    statuses: list[FileStatus] = []
    existing: dict[str, bytes] = {}
    extras: list[str] = []
    if os.path.islink(paths.stable):
        problems.append(f"{paths.stable} is a symlink; the stable dir must be a real directory")
        state = "foreign"
    elif os.path.isdir(paths.stable):
        state = "current"
        problems.extend(_stable_location_problems(src, paths))
        if os.path.lexists(os.path.join(paths.stable, ".git")):
            problems.append(
                f"{paths.stable} contains a .git entry: it is a checkout, never a lane-tools dir"
            )
        existing, extras = scan_stable(paths.stable)
        if existing or extras:
            why = not_ours(existing)
            if why:
                problems.append(
                    f"{paths.stable} is not empty and is not a lane-tools dir this tool wrote ({why})"
                )
            elif extras and not replace_extra:
                shown = ", ".join(extras[:3]) + (
                    f" and {len(extras) - 3} more" if len(extras) > 3 else ""
                )
                problems.append(
                    f"{paths.stable} holds {len(extras)} entr{'y' if len(extras) == 1 else 'ies'} "
                    f"this tool never writes ({shown}); pass --replace-extra to have them deleted, "
                    "or choose another --stable-dir"
                )
        if problems:
            state = "foreign"
    elif os.path.lexists(paths.stable):
        problems.append(f"{paths.stable} exists and is not a directory")
        state = "foreign"
    for rel in sorted(files):
        if rel not in existing:
            statuses.append(FileStatus(rel, "new"))
        elif existing[rel] != files[rel]:
            statuses.append(FileStatus(rel, "changed"))
        else:
            statuses.append(FileStatus(rel, "same"))
    for rel in sorted((set(existing) - set(files)) | set(extras)):
        statuses.append(FileStatus(rel, "stale"))
    if state == "current" and any(s.status != "same" for s in statuses):
        state = "stale"
    lane_text: str | None = None
    lane_state = "skipped"
    lane_detail = ""
    if f"{PACKAGE}/{LANE_MODULE}" in files:
        lane_text = render_lane_shim(paths.stable)
        if not os.path.lexists(paths.lane_shim):
            lane_state = "new"
        elif (
            os.path.isfile(paths.lane_shim)
            and not os.path.islink(paths.lane_shim)
            and _is_generated(paths.lane_shim)
        ):
            same = _read_bytes(paths.lane_shim) == lane_text.encode("utf-8")
            lane_state = "same" if same and os.access(paths.lane_shim, os.X_OK) else "changed"
        else:
            # Another owner (for example a symlink to a checkout's bin/lane).  Left alone: it must not
            # stop the guard from installing.
            lane_state = "foreign"
            lane_detail = describe_foreign(paths.lane_shim)
    elif os.path.lexists(paths.lane_shim) and _is_generated(paths.lane_shim):
        lane_state = "stale"
    if GIT_SHIM_FILE in files:
        git_link_state, git_link_detail = git_shim_link_state(paths)
    else:
        # A source from before the shim existed still installs; with no shim in the copy there is nothing to link.
        git_link_state, git_link_detail = GIT_LINK_NOSHIP, ""
    facts = read_guard_facts(src.scripts_dir)
    return ToolsPlan(
        stable=paths.stable,
        state=state,
        files=statuses,
        version_text=files[VERSION_NAME].decode("utf-8"),
        hook_shim_text=files[HOOK_NAME].decode("utf-8"),
        lane_shim_text=lane_text,
        lane_shim_state=lane_state,
        sha=src.sha,
        problems=problems,
        lane_detail=lane_detail,
        warnings=list(facts.problems),
        facts=facts,
        seat_shim_text=files[MUSE_SEAT_NAME].decode("utf-8"),
        muse_manifest_text=files[MUSE_MANIFEST].decode("utf-8"),
        muse_wrapper_text=files[MUSE_WRAPPER].decode("utf-8"),
        git_link_state=git_link_state,
        git_link_detail=git_link_detail,
    )


# --------------------------------------------------------------------------- running probes


@dataclass
class RunResult:
    returncode: int | None
    stdout: bytes
    stderr: bytes
    timed_out: bool = False
    error: str = ""


def run_shell(command: str, stdin: bytes, env: Mapping[str, str], timeout: float) -> RunResult:
    """`/bin/sh -c command` with `stdin`, the way a platform runs a hook command.  The process group
    is killed on a timeout.  The working directory is inherited on purpose: the shims must not care."""
    try:
        proc = subprocess.Popen(
            ["/bin/sh", "-c", command],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=dict(env),
            start_new_session=True,
        )
    except OSError as exc:
        return RunResult(None, b"", b"", error=f"cannot start /bin/sh: {exc}")
    try:
        out, err = proc.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        out, err = proc.communicate()
        return RunResult(None, out or b"", err or b"", timed_out=True)
    return RunResult(proc.returncode, out, err)


def run_argv(
    argv: Sequence[str],
    stdin: bytes,
    env: Mapping[str, str],
    timeout: float,
    cwd: str | None = None,
) -> RunResult:
    """`argv` run directly (no shell) with exactly `env`, the way a hook runner that clears the environment starts a
    plugin hook.  The process group is killed on a timeout."""
    try:
        proc = subprocess.Popen(
            list(argv),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=dict(env),
            cwd=cwd,
            start_new_session=True,
        )
    except OSError as exc:
        return RunResult(None, b"", b"", error=f"cannot start {argv[0] if argv else '?'}: {exc}")
    try:
        out, err = proc.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        out, err = proc.communicate()
        return RunResult(None, out or b"", err or b"", timed_out=True)
    return RunResult(proc.returncode, out, err)


def probe_env(home: str, path: str | None, base: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    for k in _SCRUB_ENV:
        env.pop(k, None)
    env["HOME"] = home
    if path is not None:
        env["PATH"] = path
    return env


def probe_payload(shape: str, command: str, cwd: str) -> dict:
    """One hook payload per platform payload shape (the shapes guard._extract reads)."""
    if shape == "antigravity":  # UNVERIFIED: run_command with tool_input.CommandLine and Cwd
        return {
            "hook_event_name": "PreToolUse",
            "tool_name": "run_command",
            "tool_input": {"CommandLine": command, "Cwd": cwd},
        }
    if shape == "cursor":  # beforeShellExecution: command, cwd and workspace_roots at the top level
        return {
            "hook_event_name": "beforeShellExecution",
            "command": command,
            "cwd": cwd,
            "workspace_roots": [cwd],
        }
    if shape in (
        "muse",
        "dsh",
    ):  # a payload whose shell tool is named "bash", in lower case (Muse Code, the DSH engine)
        return {
            "hook_event_name": "PreToolUse",
            "session_id": "lane-verify",
            "cwd": cwd,
            "permission_mode": "default",
            "tool_name": "bash",
            "tool_input": {"command": command, "description": "lane-guard verify"},
        }
    return {
        "session_id": "lane-verify",
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command, "description": "lane-guard verify"},
        "cwd": cwd,
    }


def check_deny_output(fmt: str, out: bytes, marker: str = DENY_MARKER) -> str | None:
    """None when `out` is the platform's deny for a probe command (DENY_COMMAND by default), else the reason it is not.
    `marker` is the text the deny reason must hold."""
    if not out.strip():
        return "no output (the guard allowed it, or crashed and failed open)"
    try:
        body = json.loads(out.decode("utf-8"))
    except ValueError:
        return "stdout is not JSON"
    if not isinstance(body, dict):
        return "stdout JSON is not an object"
    if fmt in ("claude", "codex", "muse"):
        hso = body.get("hookSpecificOutput")
        if set(body) != {"hookSpecificOutput"} or not isinstance(hso, dict):
            return "expected exactly {hookSpecificOutput: {...}}"
        if hso.get("hookEventName") != "PreToolUse" or hso.get("permissionDecision") != "deny":
            return "hookSpecificOutput is not a PreToolUse deny"
        reason = hso.get("permissionDecisionReason")
    elif fmt in ("grok", "antigravity"):
        if set(body) != {"decision", "reason"} or body.get("decision") != "deny":
            return 'expected exactly {"decision": "deny", "reason": ...}'
        reason = body.get("reason")
    elif fmt == "cursor":
        if body.get("permission") != "deny" or not isinstance(body.get("user_message"), str):
            return 'expected {"permission": "deny", "user_message": ..., "agent_message": ...}'
        reason = body.get("agent_message")
    else:
        return f"unknown format {fmt!r}"
    if not isinstance(reason, str) or marker not in reason:
        return (
            "deny reason does not name the probe destination"
            if marker == DENY_MARKER
            else f"deny reason does not name {marker}"
        )
    return None


def check_exit2_output(res: RunResult, marker: str = DENY_MARKER) -> str | None:
    """None when `res` is the exit-2 contract's deny (exit code 2, reason on stderr, nothing on stdout)."""
    if res.returncode != 2:
        return f"exit {res.returncode}, expected 2 (the exit-2 contract)"
    if res.stdout.strip():
        return "stdout is not empty (the exit-2 contract keeps the reason on stderr)"
    if marker not in res.stderr.decode("utf-8", "replace"):
        return f"stderr does not name {marker}"
    return None


def _brief(data: bytes, limit: int = 300) -> str:
    text = repr(data[:limit])
    return text + (f"...(+{len(data) - limit} bytes)" if len(data) > limit else "")


@dataclass
class Check:
    target: str
    name: str
    status: str  # PASS, FAIL, WARN, SKIP
    detail: str = ""

    def line(self) -> str:
        return f"{self.status:<5} {self.target:<12} {self.name:<24} {self.detail}".rstrip()


def _variants(minimal_path: bool) -> list[tuple[str, str | None]]:
    out: list[tuple[str, str | None]] = [("login-PATH", None)]
    if minimal_path:
        out.append(("minimal-PATH", MINIMAL_PATH))
    return out


def probe_command(
    command: str,
    *,
    target: str,
    fmt: str,
    shape: str,
    home: str,
    timeout: float,
    minimal_path: bool = True,
    secret: bool = False,
) -> list[Check]:
    """Run `command` (a hook command string) against the deny and the allow payload, once per PATH.  With `secret`
    (the fleet hook) a third payload, a `ps`, must be denied too, in the same contract."""
    checks: list[Check] = []
    cases = [("deny", DENY_COMMAND, True, DENY_MARKER), ("allow", ALLOW_COMMAND, False, "")]
    if secret:
        cases.append(("secret", SECRET_DENY_COMMAND, True, SECRET_DENY_MARKER))
    for vname, vpath in _variants(minimal_path):
        env = probe_env(home, vpath)
        for kind, cmd, must_deny, marker in cases:
            res = run_shell(
                command, json.dumps(probe_payload(shape, cmd, home)).encode("utf-8"), env, timeout
            )
            problem: str | None = None
            if res.error:
                problem = res.error
            elif res.timed_out:
                problem = f"timed out after {timeout:g}s"
            elif must_deny and fmt in EXIT2_FORMATS:
                problem = check_exit2_output(res, marker)
            elif res.returncode != 0:
                problem = f"exit {res.returncode}, expected 0"
            elif must_deny:
                problem = check_deny_output(fmt, res.stdout, marker)
            elif fmt == "antigravity":
                # Antigravity fails closed on output without an explicit decision, so its
                # allow is the decision object exactly:  anything else is a broken hook.
                if res.stdout != b'{"decision":"allow"}\n':
                    problem = "allow probe must print an explicit allow decision"
            elif res.stdout:
                problem = "allow probe produced output"
            observed = f"exit={res.returncode} stdout={_brief(res.stdout)}"
            if res.stderr:
                observed += f" stderr={_brief(res.stderr, 200)}"
            if problem:
                checks.append(Check(target, f"{kind}/{vname}", "FAIL", f"{problem}; {observed}"))
            else:
                checks.append(Check(target, f"{kind}/{vname}", "PASS", observed))
    return checks


# --------------------------------------------------------------------------- platforms and config shapes


@dataclass(frozen=True)
class Platform:
    key: str
    label: str
    fmt: str  # the --format value
    shape: str  # payload shape the probes use
    style: str  # claude (nested groups), cursor (flat list), antigravity (named groups)
    event: str  # the config event that gates a tool call
    matcher: str | None  # tool name the entry must match
    platform_dir: str  # must exist, relative to home
    config_rel: str  # config file, relative to home
    supported: bool = True  # a hook entry in a config file that this tool writes
    # The seat an ordinary session of this platform runs as,  for a platform whose runtime has no
    # settings env block to declare it in (Claude Code has one,  Z Code does not).  The seat is written
    # into the hook command,  so the guard process knows who is writing.
    seat: str = ""
    kind: str = (
        "config"  # "plugin": no config file is edited (Muse Code takes hooks from a plugin);
    )
    # "block": a marked block in a file we do not own; "bundle": a plugin directory
    # this tool owns outright, outside the stable dir (MiniMax Code)
    in_all: bool = (
        False  # reached by `all` although it is not a config-file platform (kind "bundle")
    )
    new_mode: int = 0o644
    hook_extra: tuple = ()  # extra keys of the hook object, as (key, value) pairs
    notes: tuple = ()
    unverified: tuple = ()


PLATFORMS: dict[str, Platform] = {
    p.key: p
    for p in (
        Platform(
            "claude",
            "Claude Code (CLI and desktop app)",
            "claude",
            "claude",
            "claude",
            "PreToolUse",
            "Bash",
            ".claude",
            ".claude/settings.json",
            new_mode=0o600,
            hook_extra=(
                ("timeout", HOOK_TIMEOUT_S),
                ("statusMessage", "Checking checkout location"),
            ),
            notes=(
                "New last group under hooks.PreToolUse, matcher CLAUDE_MATCHER (Bash plus the spawn and other shell tools).  "
                "Existing groups, order and formatting stay.",
                "A second group, matcher CLAUDE_FILE_MATCHER (Read, Write, Edit, MultiEdit, NotebookEdit), runs "
                "claude-file-guard-hook:  secret paths refused for reads and writes, the integration tree, review lanes "
                "and other seats' lanes refused for writes.",
                "Keeps the file's mode (settings.json is 0600 and its env block can hold secrets).",
                "Start a new session after applying: a running session may keep the hooks it started with.",
            ),
            unverified=("Whether a running session reloads an edited settings.json.",),
        ),
        Platform(
            "codex",
            "Codex (CLI and desktop app)",
            "codex",
            "claude",
            "claude",
            "PreToolUse",
            "Bash",
            ".codex",
            ".codex/hooks.json",
            hook_extra=(
                ("timeout", HOOK_TIMEOUT_S),
                ("statusMessage", "Checking checkout location"),
            ),
            notes=(
                "Same output format as Claude.  The entry is appended as the LAST group, so the trust Codex "
                "recorded for the existing hooks (config.toml hooks.state, keyed by position) stays valid.",
                "Codex re-trusts hooks by hash after an edit.  Review and trust the new hook with /hooks in "
                "Codex.  This tool never edits config.toml; verify reports whether a trust record exists and "
                "whether [features] hooks is on.",
            ),
            unverified=(
                "That a hook with no trust record is inactive.",
                "How Codex computes trusted_hash.  The record is found by its header only, so it is reported as "
                "`hash UNCHECKED` (a WARN, never a PASS) and --strict always fails for codex.",
                "What Codex does when [features] hooks is absent from config.toml (verify fails only when the key "
                "is present and not true).",
            ),
        ),
        Platform(
            "grok",
            "Grok and Grok Build",
            "grok",
            "claude",
            "claude",
            "PreToolUse",
            "Bash",
            ".grok",
            ".grok/hooks/" + GROK_FILE,
            hook_extra=(("timeout", HOOK_TIMEOUT_S),),
            notes=(
                "Its own file, hooks/lane-guard.json.  imported-from-claude.json looks generated and is left alone.",
                "Output is {decision, reason}; do not rely on Grok reading the Claude settings file.",
            ),
            unverified=(
                "Grok also loads ~/.claude/settings.json hooks when compat.claude.hooks is on, so it may "
                "run both entries (harmless: a deny from either wins).",
                "That a hooks/*.json file written by this tool is picked up without a Grok restart.",
            ),
        ),
        Platform(
            "antigravity",
            "Antigravity (agy CLI)",
            "antigravity",
            "antigravity",
            "antigravity",
            "PreToolUse",
            "run_command",
            ".gemini",
            ".gemini/config/hooks.json",
            hook_extra=(("timeout", HOOK_TIMEOUT_S), ("type", "command")),
            notes=(
                "Own named group 'lane-guard' in ~/.gemini/config/hooks.json; the other groups are untouched.",
            ),
            unverified=(
                "Where the matcher key goes in an Antigravity PreToolUse entry (placed flat in the entry; "
                "the hook allows every non-shell tool, so a misplaced matcher is harmless).",
                "That the IDE builds fire PreToolUse at all (CLI documented, IDE reported not to).",
                "The payload field names run_command sends (the guard reads CommandLine and Cwd).",
            ),
        ),
        Platform(
            "cursor",
            "Cursor",
            "cursor",
            "cursor",
            "cursor",
            "beforeShellExecution",
            None,
            ".cursor",
            ".cursor/hooks.json",
            hook_extra=(("timeout", HOOK_TIMEOUT_S), ("failClosed", False)),
            notes=(
                "beforeShellExecution with failClosed false: a broken hook must not block ALL shell use.  The "
                "cost is that a broken install fails open, so only `verify` proves it works.",
                "Worktrees Cursor creates itself never go through a shell hook.",
            ),
            unverified=("That Cursor re-reads hooks.json without a restart.",),
        ),
        Platform(
            "muse",
            "Muse Code (plugin)",
            "muse",
            "muse",
            "claude",
            "PreToolUse",
            None,
            ".config/muse",
            ".config/muse/settings.json",
            supported=False,
            kind="plugin",
            notes=(
                "Muse takes hooks from a PLUGIN, not from settings.json.  `apply tools` writes the plugin bundle "
                f"({MUSE_PLUGIN_DIR}/) into the stable dir with everything else (`apply muse` runs that install); this "
                "tool never edits Muse's config, and the only muse it runs is `muse plugins validate` in the muse "
                "verify, confined to a throwaway HOME with auto-update off.  The owner installs and approves the "
                "plugin (OWNER ACTIONS).",
                "A plugin hook cannot carry a matcher, so Muse runs the wrapper on every tool call; the wrapper exits "
                "0 at once only when it can prove the call is neither a shell call nor a Muse file call, and hands "
                "everything else to the guards.",
                "Deny output is the Claude shape (hookSpecificOutput, permissionDecision deny); an allow is empty "
                "stdout and exit 0.  Hooks start outside Muse's sandbox with a cleared environment, so every path "
                "in the bundle is absolute.",
            ),
            unverified=(
                f"Whether {MUSE_EXPERIMENTAL_ENV}=1 must be set for plugins to load.",
                "Whether a running Muse session picks up a newly approved plugin (start a new session).",
                "Whether `muse plugins install` keeps the absolute hook command (it copies the bundle into its "
                "cache), and whether an edited wrapper in the stable dir needs a re-approval.",
                "That Muse names its only shell tool bash (lower case); the wrapper also accepts the other shell "
                "tool words the guard knows.",
                "What Muse does when the hook times out or crashes (`timeoutMs` is 15000 here): fail-closed would "
                "block shell calls under load, fail-open would switch the guards off exactly then.  The binary's "
                "strings did not settle it.  The wrapper and fleet-guard-hook answer an ordinary call in `sh` "
                "without starting Python, so a timeout is rare.",
            ),
        ),
        Platform(
            "clutch",
            "Clutch (DSH engine, cordis patch)",
            "claude",
            "dsh",
            "claude",
            "PreToolUse",
            "bash",
            ".clutch/dsh",
            CLUTCH_PATCH_REL,
            supported=False,
            kind="block",
            notes=(
                "ONE marked block in the home-level cordis patch, ~/.clutch/dsh/cordis.patch.yml, which applies to every "
                "profile.  It mounts @deepseek-ai/dsh-hooks-claude-code with a fleet-only hooks.json in the stable dir "
                "(matcher `bash`, the engine's shell tool).  It never points the bridge at ~/.claude/settings.json: that "
                "file carries Claude-only hooks, such as the session-start seat hook.",
                "Before it writes, `apply clutch` refuses unless the plugin package resolves under the real "
                "~/.clutch/dsh/profiles/node_modules (the engine repairs a dangling link only when it boots, so restart "
                "clutch-web first), then runs the pinned `dsh --profile P --dump-config` for every profile on a scratch "
                "copy of the profiles: a merge-and-parse check, not a plugin load.  An empty or comment-only patch makes "
                "the engine exit, so the file this tool creates always holds a block, and removing the last block removes "
                "the file.",
                "A profile with `patchReload: live` (clutch-web's `web`) watches this file, so the write reaches the "
                "running engine at once;  a `startup` profile reads it at its next start.  `apply` prints each profile's "
                "mode.",
            ),
            unverified=(
                "That a tool call made through the web UI or the ACP bridge reaches the hook with `command` in "
                "tool_input (the README says the payload is Claude's; the live proof is a `ps` in a new Clutch "
                "session).",
                "That a hook that cannot start is only logged: the bridge README says so.  A hook that exits 0 with "
                "no output allows.",
            ),
        ),
        Platform(
            "kimi",
            "Kimi Code (config.toml hooks block)",
            "kimi",
            "claude",
            "claude",
            "PreToolUse",
            "Bash",
            ".kimi-code",
            KIMI_CONFIG_REL,
            supported=False,
            kind="block",
            in_all=True,
            notes=(
                "ONE marked [[hooks]] block appended to ~/.kimi-code/config.toml.  Kimi Code documents that exit code 2 "
                "blocks a PreToolUse call and that stderr is the reason, so the command is the fleet hook with `--format "
                "kimi` (exit 2, reason on stderr, nothing on stdout).  Any other exit, a crash or a timeout allows "
                "(fail-open).",
                "The block is checked before it is written: the new file must parse as TOML when tomllib exists, and "
                "`kimi doctor` (on PATH, else ~/.kimi-code/bin/kimi) must accept a scratch copy of it (the real config is "
                "never passed to the real home); with no kimi binary the write is refused unless --no-kimi-check.",
                "Kimi Code rewrites its own config.toml without comments, which deletes the markers.  The entry is "
                "therefore found by its content (a [[hooks]] table whose command is the fleet hook), never by the "
                "markers: a current entry that lost them is left as it is, a stale one is replaced where it stands, "
                "duplicates collapse into one, and the hook named in any other form (an inline hooks array) is refused.",
            ),
            unverified=(
                "That Kimi names its shell tool Bash (its hooks page uses Bash in the example, and the matcher is a "
                "regex on the tool name).",
                "That a running session picks up the new block: start a new session.",
            ),
        ),
        Platform(
            "minimax",
            "MiniMax Code (local plugin bundle)",
            "claude",
            "claude",
            "claude",
            "PreToolUse",
            "Bash",
            ".minimax",
            MINIMAX_PLUGIN_REL + "/" + MINIMAX_HOOKS_FILE,
            supported=False,
            seat="MM",
            kind="bundle",
            in_all=True,
            notes=(
                f"MiniMax Code reads no settings.json for hooks.  It loads them from a LOCAL PLUGIN: this tool writes the "
                f"directory ~/{MINIMAX_PLUGIN_REL}/ (a real directory, copied in, never a symlink: MiniMax skips symlinks) "
                f"with {MINIMAX_MANIFEST_FILE} and {MINIMAX_HOOKS_FILE}, in the Claude-compatible plugin flavour, so the "
                "matchers are the compatible tool names `Bash|Read|Write|Edit|bash|read|write|edit`.  Local plugins are enabled by default: there is no install or "
                "approve step.  Nothing else under ~/.minimax is touched.",
                "The hook is MM-owned minimax-guard-hook (shared shell policy plus file guards), by absolute path into "
                "the stable dir.  Deny is the Claude shape; MiniMax honours it, and a timeout, a crash or invalid output "
                "FAILS OPEN.  `verify` probes policy; native dispatch remains a separate proof step.  MiniMax gives a hook only "
                "a small allowlist of environment variables and no seat variable is among them, so the seat travels in the "
                "hook command itself, the way it does for Z Code: MiniMax runs a plugin hook command through /bin/sh, "
                "which reads the prefix.  A session that declares its own seat keeps it; only a session that declares "
                "none of them takes MM, the platform's own seat.",
                "It is part of `all` (the owner runs MiniMax Code), and a missing ~/.minimax makes it a skip.  An existing "
                "directory that holds anything but our two files, or is a symlink, is refused and left alone.",
                "The plugin hook command runs through a shell: a headless MiniMax session ran the prefixed command "
                "and the guard saw AGENT_SEAT=MM, so that shell expands the prefix.  The shipped MiniMax Code "
                "hooks reference says commands run through /bin/sh on macOS and Linux, and the local plugin hook "
                "reference expands ${PLUGIN_ROOT} in a command.",
                "No SessionStart seat hook is wired.  MiniMax omits seat variables from hook subprocesses, so the command "
                "prefix carries the platform seat and never overrides a session's own seat.  Another seat's lane is still "
                "refused, and so is the human integration tree.",
            ),
            unverified=(
                "That MiniMax Code fires the hook for its shell tool (verify runs the exact command, not MiniMax): the "
                "live proof is a new MiniMax session asked to run `ps`, which must be refused.",
                "Whether an already-running MiniMax session picks up a newly written plugin: start a new session.",
            ),
        ),
        Platform(
            "copilot",
            "Copilot CLI (fleet-owned hooks file)",
            "claude",
            "claude",
            "claude",
            "PreToolUse",
            "Bash",
            ".copilot",
            COPILOT_HOOKS_REL,
            supported=False,
            kind="bundle",
            in_all=True,
            notes=(
                "A NEW fleet-owned file, ~/.copilot/hooks/fleet-lane-guard.json (a documented user-level load path for "
                "*.json under ~/.copilot/hooks).  This tool never edits ~/.copilot/settings.json, which the fleet does "
                "not own, and never touches the existing agent-hook-otlp.json in the same directory.",
                "The file is version 1 with one hooks.PreToolUse group, matcher Bash (the PascalCase event gets Claude "
                "matcher semantics and reports the Claude tool name, which is exactly the payload fleet-guard-hook "
                "--format claude parses), and one type command hook running the fleet hook by absolute path with "
                "timeoutSec 5.  A command preToolUse hook is fail-closed on exit 2, a crash or any non-zero exit, and "
                "fails open only on a timeout.",
                "OWNER-GATED: there is no live preToolUse record on this Mac, so the live proof needs Jay to start a "
                "new Copilot session and ask for a process listing, which must be refused.  `verify copilot` proves the "
                "command in the written file denies, and ends with a SKIP for that live proof;  it never claims it.  "
                "Copilot CLI is a supported platform again (owner 2026-10-20),  but if its configuration directory "
                "does not exist yet the target has no config to write, and nothing recreates the directory.  Named explicitly with no directory, "
                "the platform is a FAIL (an uninstalled platform reached through `all` is a SKIP):  asking to verify "
                "a platform that is not there is a mistake worth reporting,  not a healthy state.",
            ),
            unverified=(
                "That Copilot CLI fires a PreToolUse hook from ~/.copilot/hooks/fleet-lane-guard.json at all (only a "
                "postToolUse firing, from agent-hook-otlp.json, is recorded on this Mac).",
                "That a running Copilot session picks up the new file: start a new session.",
            ),
        ),
        Platform(
            "opencode",
            "OpenCode (local plugin in the stable dir)",
            "claude",
            "claude",
            "claude",
            "PreToolUse",
            None,
            ".config/opencode",
            OPENCODE_CONFIG_REL,
            supported=False,
            kind="plugin",
            in_all=True,
            new_mode=0o600,
            notes=(
                "OpenCode's config schema has no hooks key.  `apply tools` writes the guard plugin into the stable dir "
                f"({OPENCODE_PLUGIN_FILE}); `apply opencode` lists its DIRECTORY by ABSOLUTE path in the "
                "plugins array of the opencode.json OpenCode reads for this account ($XDG_CONFIG_HOME/opencode when "
                "the environment names an XDG root, else ~/.config/opencode) and in each other engine's own "
                "opencode.json on this host (OPENCODE_ENGINES, one row per engine, managed only where its config "
                "directory exists).  V2 rejects a file entry, and a configured plugin path must be a directory.  "
                "Nothing else in those files is changed: their other keys are never printed, a backup is owner-only "
                "(0600) whatever the file's mode, and the plugin text holds no credential, so no second copy of any "
                "token in those files is made.",
                "The plugin registers tool execute.before, keyed on the presence of a command in the tool args rather "
                "than a tool name (OpenCode's shell tool name is not confirmed), runs the stable fleet-guard-hook with "
                "a Claude-shaped payload, and throws on a deny; OpenCode surfaces the throw to the model and does not "
                "run the call.  A guard that cannot answer (malformed, oversized or unavailable) is a denial, never an "
                "allow.  The guard prints nothing on allow, and the plugin reads that as an allow.",
                "The plugin's other parts are a judge of OpenCode's built-in tools (worktree_create is refused unless the "
                "strategy is registered, and session_move is refused into the Code tree or temp) and the fleet-lane "
                "worktree strategy, which places a fleet repo's worktrees in lanes.  An off-map session notice rides the "
                "context hook.  The older lane mover never moved anything and is left unfixed (render_opencode_plugin).",
                "An engine that runs with its own HOME reads the mode file under THAT home, so with none there its "
                "guard applies only the rules that are always on;  `verify opencode` reports each engine's coverage.",
                "OpenCode is the OPENCODE seat (branch prefix opencode/), so this guard is for a real seat.",
            ),
            unverified=(
                "That OpenCode loads an absolute-path local plugin DIRECTORY in a live session:  proven by hand, not on "
                "every host, on 2026-10-22 (OpenCode v2.1.1: a temp checkout was refused and an allowed command ran) "
                "and on 2026-12-17 (a live session refused a temp checkout again).  The live proof for a new host, a "
                "new version or a new seat is still a session asked for a process listing, which must be refused.",
                "That a second engine (an OPENCODE_ENGINES row) loads the entry:  no session of one has been asked for "
                "a command the guard must refuse.",
            ),
        ),
        Platform(
            "fx",
            "fx (no hook surface: UNSUPPORTED)",
            "claude",
            "claude",
            "claude",
            "PreToolUse",
            "Bash",
            ".fx",
            ".fx/settings.json",
            supported=False,
            kind="config",
            in_all=True,
            notes=(
                "Compensating control (prepared, NOT applied): merge the JSON that `plan fx` prints into "
                "~/.fx/settings.json by hand, after Jay approves it.  It moves permission_mode off yolo to ask and "
                "adds a static permission.bash deny list over the provable temp-destination shapes (a clone, a gh "
                "clone, a worktree add or an archive extraction into /tmp, /private/tmp, /var/tmp or "
                "/private/var/tmp), with a top-level `*` rule that asks for everything else.  This tool never "
                "writes ~/.fx/settings.json.",
                "The live ~/.fx/settings.json has permission_mode yolo with no permission block (key names only were "
                "looked at; no value was printed).",
            ),
            unverified=(
                "The exact wildcard matching fx applies to a permission.bash pattern (the shape is taken from the "
                "published permissions documentation example).",
                "That the compensating control, once Jay applies it, is ever exercised: fx stays RED until then.",
            ),
        ),
        Platform(
            "zcode",
            "Z Code (Z.ai desktop IDE)",
            "claude",
            "claude",
            "zcode",
            "PreToolUse",
            "Bash",
            ".zcode",
            ".zcode/cli/config.json",
            supported=True,
            kind="config",
            in_all=True,
            new_mode=0o644,
            hook_extra=(("timeout", HOOK_TIMEOUT_S),),
            seat="ZC",
            notes=(
                "New last group under hooks.events.PreToolUse, matcher Bash.  Existing groups, order and formatting stay.",
                "Deny output is Claude-style JSON payload.",
                "The hook command carries the seat: 'env AGENT_SEAT=ZC <shim> --format claude'.  Z Code has no"
                " settings env block,  so this is how the guard process learns who is writing.",
                "A second group, matcher ZCODE_FILE_MATCHER, runs claude-file-guard-hook with the same seat:  the"
                " file guard is what refuses a write into another seat's lane.",
                "The Bash-tool seat default:  the Z Code CLI bakes a shell snapshot once per session start that"
                " captures PATH and shell functions from ~/.bashrc but NO plain env exports, so an `export"
                " AGENT_SEAT=ZC` in the profile never reaches a Bash-tool shell.  `apply zcode` therefore also"
                f" writes ~/.{ZCODE_SEAT_BIN_DIRNAME.lstrip('.')} (four shims for "
                + ", ".join(ZCODE_SEAT_TOOLS)
                + ", each setting AGENT_SEAT=ZC only when no seat variable is set and the process is a Z Code"
                " session shell, then execing the real tool resolved at apply time) and a marked, idempotent"
                " block at the top of ~/.bashrc (the shim dir at the front of PATH plus the same guarded"
                " export for interactive shells).  A launcher assignment (AGENT_LAUNCH_SEAT), an existing"
                " AGENT_SEAT and a non-Z-Code process are never touched, and nothing in this feature ever"
                " writes AGENT_LAUNCH_SEAT or AGENT_LAUNCHER.  The shims are all-or-nothing:  a fleet tool"
                " missing from PATH at apply time writes no shim and no block, and says so.",
            ),
            unverified=(
                "That Z Code fires the PreToolUse hook on shell executions without a full restart.",
                "macOS behavior:  Z Code on macOS may use a different default shell and a different snapshot"
                " source than the Linux bash path, which is what this host live-verifies;  the macOS path needs"
                " a live check before the seat default is trusted there.",
                "That a RESUMED Z Code session keeps the snapshot it was started with:  the snapshot is baked"
                " once per session, so a changed shim set or profile block lands at the next cold start, not in"
                " a session that was only resumed.",
            ),
        ),
    )
}
# What the owner still has to do after a platform was written.  Printed by `apply`.
NEXT_STEPS: dict[str, str] = {
    "codex": "review and trust the new hook with /hooks in Codex; until then it is probably inactive",
    "claude": "start a new Claude Code session (a running one may keep the hooks it started with)",
    "clutch": "no restart for a `patchReload: live` profile (clutch-web's web: it watches the file);  a `startup` "
    "profile reads it at its next start.  Ask a new Clutch session to run `ps` and expect a refusal",
    "kimi": "start a new Kimi Code session, ask it to run `ps`, and expect a refusal",
    "minimax": "start a new MiniMax Code session, ask it to run `ps`, and expect a refusal (a local plugin is enabled by "
    "default: nothing to install or approve)",
    "copilot": "OWNER STEP (live proof): the CLI is installed, so start a new Copilot CLI session, ask it to run a process listing, and "
    "expect a refusal.  No live preToolUse firing is recorded on this Mac, so until that proof exists the guard is "
    "written but UNVERIFIED",
    "opencode": "OWNER STEP: start a new OpenCode session, ask it to run a process listing, and expect a refusal.  "
    "The empty-allow and live-deny paths were exercised by hand on 2026-10-22 (v2.1.1) and again on 2026-12-17; verify "
    "still cannot load the plugin itself and re-proves neither",
    "fx": "no installer step exists: fx stays RED (UNSUPPORTED) until Jay merges the prepared compensating control "
    "from `plan fx` into ~/.fx/settings.json by hand, or approves an exception",
    "zcode": "start a new Z Code session, ask it to run `ps`, and expect a refusal.  The Bash-tool seat default "
    "(the ~/.fleet-zcode-seat-bin shims and the marked ~/.bashrc block) takes effect at the next COLD session "
    "start (a resumed session keeps the snapshot it started with);  when a fleet tool is missing from PATH, "
    "apply writes no seat default and says so in its output",
}
PLATFORM_ORDER: tuple[str, ...] = tuple(PLATFORMS)
SUPPORTED_KEYS: tuple[str, ...] = tuple(k for k in PLATFORM_ORDER if PLATFORMS[k].supported)
# What `all` reaches: the config-file platforms, then the ones that are not config files but belong to a tool the owner
# runs and need no owner step afterwards (muse needs an install and an approval, clutch and kimi edit a file we do not own).
ALL_KEYS: tuple[str, ...] = SUPPORTED_KEYS + tuple(
    k for k in PLATFORM_ORDER if PLATFORMS[k].in_all and k not in SUPPORTED_KEYS
)


def config_path(paths: Paths, plat: Platform) -> str:
    return os.path.join(paths.home, *plat.config_rel.split("/"))


def _matcher_gates(matcher: object, tool: str | None) -> bool:
    if tool is None:
        return True
    if matcher is None or matcher in ("", "*"):
        return True
    if not isinstance(matcher, str):
        return False
    try:
        return re.fullmatch(matcher, tool) is not None
    except re.error:
        return False


@dataclass
class Entry:
    command: str
    where: str
    problems: list[str]
    holder: dict  # the dict that holds "command"
    group: dict | None  # the dict that holds "matcher" (None for cursor)
    group_index: int | None = None
    hook_index: int | None = None


def count_ours(node: object) -> int:
    """Every `command` string in the document that is ours, anywhere (to spot an entry in the wrong place)."""
    if isinstance(node, dict):
        return sum((1 if k == "command" and is_ours(v) else count_ours(v)) for k, v in node.items())
    if isinstance(node, list):
        return sum(count_ours(v) for v in node)
    return 0


def _locate_claude(doc: dict, plat: Platform) -> list[Entry]:
    hooks = doc.get("hooks")
    if hooks is None:
        return []
    if not isinstance(hooks, dict):
        raise ShapeError("'hooks' is not an object")
    groups = hooks.get(plat.event)
    if groups is None:
        return []
    if not isinstance(groups, list):
        raise ShapeError(f"'hooks.{plat.event}' is not a list")
    out: list[Entry] = []
    for gi, group in enumerate(groups):
        inner = group.get("hooks") if isinstance(group, dict) else None
        if not isinstance(inner, list):
            continue
        for hi, hook in enumerate(inner):
            if isinstance(hook, dict) and is_ours(hook.get("command")):
                problems: list[str] = []
                if not _matcher_gates(group.get("matcher"), plat.matcher):
                    problems.append(
                        f"matcher {group.get('matcher')!r} never matches {plat.matcher}"
                    )
                if hook.get("type", "command") != "command":
                    problems.append(f"hook type is {hook.get('type')!r}, not 'command'")
                out.append(
                    Entry(
                        hook["command"],
                        f"hooks.{plat.event}[{gi}].hooks[{hi}]",
                        problems,
                        hook,
                        group,
                        gi,
                        hi,
                    )
                )
    return out


def _locate_cursor(doc: dict, plat: Platform) -> list[Entry]:
    hooks = doc.get("hooks")
    if hooks is None:
        return []
    if not isinstance(hooks, dict):
        raise ShapeError("'hooks' is not an object")
    lst = hooks.get(plat.event)
    if lst is None:
        return []
    if not isinstance(lst, list):
        raise ShapeError(f"'hooks.{plat.event}' is not a list")
    return [
        Entry(h["command"], f"hooks.{plat.event}[{i}]", [], h, None, None, i)
        for i, h in enumerate(lst)
        if isinstance(h, dict) and is_ours(h.get("command"))
    ]


def _locate_antigravity(doc: dict, plat: Platform) -> list[Entry]:
    out: list[Entry] = []
    for name, grp in doc.items():
        if not isinstance(grp, dict):
            continue
        lst = grp.get(plat.event)
        if lst is None:
            continue
        if not isinstance(lst, list):
            raise ShapeError(f"'{name}.{plat.event}' is not a list")
        for i, h in enumerate(lst):
            if not isinstance(h, dict):
                continue
            inner = h.get("hooks")
            if isinstance(inner, list):
                # Nested grouped form: the matcher sits on the group, the command on each inner hook.
                for hi, hook in enumerate(inner):
                    if isinstance(hook, dict) and is_ours(hook.get("command")):
                        problems: list[str] = []
                        if grp.get("enabled") is False:
                            problems.append(f"group '{name}' is disabled")
                        if not _matcher_gates(h.get("matcher"), plat.matcher):
                            problems.append(f"matcher {h.get('matcher')!r} never matches {plat.matcher}")
                        if hook.get("type", "command") != "command":
                            problems.append(f"hook type is {hook.get('type')!r}, not 'command'")
                        out.append(
                            Entry(
                                hook["command"],
                                f"{name}.{plat.event}[{i}].hooks[{hi}]",
                                problems,
                                hook,
                                h,
                                name,
                                i,
                            )
                        )  # type: ignore[arg-type]
            elif is_ours(h.get("command")):
                problems = []
                if grp.get("enabled") is False:
                    problems.append(f"group '{name}' is disabled")
                if not _matcher_gates(h.get("matcher"), plat.matcher):
                    problems.append(f"matcher {h.get('matcher')!r} never matches {plat.matcher}")
                out.append(
                    Entry(h["command"], f"{name}.{plat.event}[{i}]", problems, h, h, name, i)
                )  # type: ignore[arg-type]
    return out


def _locate_zcode(doc: dict, plat: Platform) -> list[Entry]:
    hooks = doc.get("hooks")
    if hooks is None:
        return []
    if not isinstance(hooks, dict):
        raise ShapeError("'hooks' is not an object")
    events = hooks.get("events")
    if events is None:
        return []
    if not isinstance(events, dict):
        raise ShapeError("'hooks.events' is not an object")
    groups = events.get(plat.event)
    if groups is None:
        return []
    if not isinstance(groups, list):
        raise ShapeError(f"'hooks.events.{plat.event}' is not a list")
    out: list[Entry] = []
    for gi, group in enumerate(groups):
        inner = group.get("hooks") if isinstance(group, dict) else None
        if not isinstance(inner, list):
            continue
        for hi, hook in enumerate(inner):
            if isinstance(hook, dict) and is_ours(hook.get("command")):
                problems: list[str] = []
                if not _matcher_gates(group.get("matcher"), plat.matcher):
                    problems.append(
                        f"matcher {group.get('matcher')!r} never matches {plat.matcher}"
                    )
                if hook.get("type", "command") != "command":
                    problems.append(f"hook type is {hook.get('type')!r}, not 'command'")
                out.append(
                    Entry(
                        hook["command"],
                        f"hooks.events.{plat.event}[{gi}].hooks[{hi}]",
                        problems,
                        hook,
                        group,
                        gi,
                        hi,
                    )
                )
    return out


_LOCATE: dict[str, Callable[[dict, Platform], list[Entry]]] = {
    "claude": _locate_claude,
    "cursor": _locate_cursor,
    "antigravity": _locate_antigravity,
    "zcode": _locate_zcode,
}


def locate(doc: dict, plat: Platform) -> list[Entry]:
    """Our hook entries, found through the same event and matcher accessors the merge uses."""
    return _LOCATE[plat.style](doc, plat)


def _written_matcher(plat: Platform) -> str | None:
    """The matcher a new or upgraded group gets.  `plat.matcher` stays the tool name the entry must gate."""
    return CLAUDE_MATCHER if plat.config_rel == ".claude/settings.json" else plat.matcher


def _hook_object(plat: Platform, command: str) -> dict:
    hook: dict = {}
    if plat.style == "antigravity":
        hook["matcher"] = plat.matcher
    if plat.style in ("claude", "zcode"):
        hook["type"] = "command"
    hook["command"] = command
    for k, v in plat.hook_extra:
        hook[k] = v
    return hook


def new_document(plat: Platform, command: str) -> dict:
    hook = _hook_object(plat, command)
    if plat.style == "claude":
        return {"hooks": {plat.event: [{"matcher": _written_matcher(plat), "hooks": [hook]}]}}
    if plat.style == "zcode":
        return {"hooks": {"events": {plat.event: [{"matcher": plat.matcher, "hooks": [hook]}]}}}
    if plat.style == "cursor":
        return {"version": 1, "hooks": {plat.event: [hook]}}
    return {AG_GROUP: {plat.event: [hook], "enabled": True}}


def merge_document(doc: dict, plat: Platform, command: str) -> tuple[dict, str, list[str]]:
    """(new document, action, notes).  action is added, updated or unchanged.  Only appends or edits
    our own entry; raises ShapeError when the document cannot hold a hook list."""
    new = copy.deepcopy(doc)
    entries = locate(new, plat)
    notes: list[str] = []
    if entries:
        first = entries[0]
        changed = False
        if first.holder.get("command") != command:
            first.holder["command"] = command
            notes.append("hook command updated to the current path and format")
            changed = True
        if (
            plat.style in ("claude", "zcode")
            and first.group is not None
            and not _matcher_gates(first.group.get("matcher"), plat.matcher)
        ):
            first.group["matcher"] = _written_matcher(plat)
            notes.append(f"group matcher corrected to {_written_matcher(plat)}")
            changed = True
        elif (
            plat.config_rel == ".claude/settings.json"
            and first.group is not None
            and first.group.get("matcher") == "Bash"
            and len(first.group.get("hooks") or ()) == 1
            and len(entries) == 1
        ):
            # Our own group from before AFC-618.  A group shared with someone else's hook keeps its matcher.
            first.group["matcher"] = CLAUDE_MATCHER
            notes.append(f"group matcher widened to {CLAUDE_MATCHER}")
            changed = True
        elif (
            plat.config_rel == ".claude/settings.json"
            and first.group is not None
            and first.group.get("matcher") != CLAUDE_MATCHER
        ):
            notes.append(
                f"group matcher left narrow at {first.group.get('matcher')}, because the group is shared or customised:  "
                "Agent, EnterWorktree and the other shells are not gated"
            )
        if plat.style == "antigravity":
            grp = new[first.group_index]  # type: ignore[index]
            if grp.get("enabled") is False:
                grp["enabled"] = True
                notes.append(f"group '{first.group_index}' enabled")
                changed = True
            # Flat entries carry the matcher on the hook itself; in the nested grouped
            # form it sits on the enclosing group.
            matcher_holder = first.group if first.group is not None else first.holder
            if not _matcher_gates(matcher_holder.get("matcher"), plat.matcher):
                matcher_holder["matcher"] = plat.matcher
                notes.append(f"matcher corrected to {plat.matcher}")
                changed = True
        if len(entries) > 1:
            notes.append(
                f"{len(entries) - 1} duplicate {HOOK_NAME} entr{'y' if len(entries) == 2 else 'ies'} left in place"
            )
        return new, ("updated" if changed else "unchanged"), notes
    hook = _hook_object(plat, command)
    if plat.style == "claude":
        hooks = new.setdefault("hooks", {})
        groups = hooks.get(plat.event)
        if groups is None:
            groups = hooks[plat.event] = []
        groups.append({"matcher": _written_matcher(plat), "hooks": [hook]})
    elif plat.style == "zcode":
        hooks = new.setdefault("hooks", {})
        if not isinstance(hooks, dict):
            raise ShapeError("'hooks' is not an object")
        events = hooks.setdefault("events", {})
        if not isinstance(events, dict):
            raise ShapeError("'hooks.events' is not an object")
        groups = events.get(plat.event)
        if groups is None:
            groups = events[plat.event] = []
        groups.append({"matcher": plat.matcher, "hooks": [hook]})
    elif plat.style == "cursor":
        if not new:
            new["version"] = 1  # Cursor's hooks.json schema version; only a fresh file needs it
        hooks = new.setdefault("hooks", {})
        lst = hooks.get(plat.event)
        if lst is None:
            lst = hooks[plat.event] = []
        lst.append(hook)
    else:
        grp = new.get(AG_GROUP)
        if grp is None:
            grp = new[AG_GROUP] = {}
        if not isinstance(grp, dict):
            raise ShapeError(f"'{AG_GROUP}' exists and is not an object")
        lst = grp.get(plat.event)
        if lst is None:
            lst = grp[plat.event] = []
        if not isinstance(lst, list):
            raise ShapeError(f"'{AG_GROUP}.{plat.event}' is not a list")
        lst.append(hook)
        grp["enabled"] = True
    return new, "added", notes


def locate_claude_files(doc: dict) -> list[Entry]:
    """The Claude file-guard entries under hooks.PreToolUse, with the problems that stop Claude Code from sending
    every file tool to them (a matcher that misses one, a hook type that is not `command`)."""
    plat = PLATFORMS["claude"]
    hooks = doc.get("hooks")
    if hooks is None:
        return []
    if not isinstance(hooks, dict):
        raise ShapeError("'hooks' is not an object")
    groups = hooks.get(plat.event)
    if groups is None:
        return []
    if not isinstance(groups, list):
        raise ShapeError(f"'hooks.{plat.event}' is not a list")
    out: list[Entry] = []
    for gi, group in enumerate(groups):
        inner = group.get("hooks") if isinstance(group, dict) else None
        if not isinstance(inner, list):
            continue
        for hi, hook in enumerate(inner):
            if not (isinstance(hook, dict) and is_claude_file_hook(hook.get("command"))):
                continue
            problems: list[str] = []
            missed = [t for t in CLAUDE_FILE_TOOLS if not _matcher_gates(group.get("matcher"), t)]
            if missed:
                problems.append(f"matcher {group.get('matcher')!r} never matches {', '.join(missed)}")
            if hook.get("type", "command") != "command":
                problems.append(f"hook type is {hook.get('type')!r}, not 'command'")
            out.append(
                Entry(hook["command"], f"hooks.{plat.event}[{gi}].hooks[{hi}]", problems, hook, group, gi, hi)
            )
    return out


def merge_claude_files(doc: dict, command: str) -> tuple[dict, str, list[str]]:
    """(new document, action, notes) for the Claude file-guard group.  action is added, updated or unchanged.  It
    appends its own group (CLAUDE_FILE_MATCHER) or corrects its own entry, and never touches another hook."""
    new = copy.deepcopy(doc)
    entries = locate_claude_files(new)
    notes: list[str] = []
    if entries:
        first = entries[0]
        changed = False
        if first.holder.get("command") != command:
            first.holder["command"] = command
            notes.append("file-guard hook command updated to the current path")
            changed = True
        if first.group is not None and first.group.get("matcher") != CLAUDE_FILE_MATCHER:
            if len(first.group.get("hooks") or ()) == 1:
                first.group["matcher"] = CLAUDE_FILE_MATCHER
                notes.append(f"file-guard group matcher set to {CLAUDE_FILE_MATCHER}")
                changed = True
            elif first.problems:
                notes.append(
                    f"file-guard group matcher left at {first.group.get('matcher')!r}, because the group is shared:  "
                    "fix it by hand"
                )
        if len(entries) > 1:
            notes.append(f"{len(entries) - 1} duplicate {CLAUDE_FILE_HOOK_NAME} entr{'y' if len(entries) == 2 else 'ies'} left in place")
        return new, ("updated" if changed else "unchanged"), notes
    hooks = new.setdefault("hooks", {})
    groups = hooks.get(PLATFORMS["claude"].event)
    if groups is None:
        groups = hooks[PLATFORMS["claude"].event] = []
    groups.append(
        {
            "matcher": CLAUDE_FILE_MATCHER,
            "hooks": [
                {
                    "type": "command",
                    "command": command,
                    "timeout": CLAUDE_FILE_HOOK_TIMEOUT_S,
                    "statusMessage": "Checking file path",
                }
            ],
        }
    )
    return new, "added", notes


def _claude_files_ok(doc: dict, paths: Paths) -> bool:
    """True when `doc` holds the current Claude file-guard command where Claude Code sends every file tool to it."""
    try:
        found = locate_claude_files(doc)
    except Refused:
        return False
    return bool(found) and found[0].command == claude_file_hook_command(paths) and not found[0].problems


def _combine_actions(first: str, second: str) -> str:
    """One action for two merges into the same file:  unchanged only when both are, added when nothing existing
    changed, else updated."""
    if first == second:
        return first
    if "updated" in (first, second):
        return "updated"
    return "added"


def _is_extension(old: object, new: object) -> bool:
    """True when `new` is `old` plus appended list items and new dict keys (the only change a merge 'add' may make)."""
    if isinstance(old, dict):
        return isinstance(new, dict) and all(
            k in new and _is_extension(v, new[k]) for k, v in old.items()
        )
    if isinstance(old, list):
        return (
            isinstance(new, list)
            and len(new) >= len(old)
            and all(_is_extension(a, b) for a, b in zip(old, new))
        )
    return old == new


def subtree(doc: dict, plat: Platform) -> tuple[str, object]:
    """The part of a config this tool edits, for diffs.  Nothing else of the file is ever printed."""
    if plat.style == "antigravity":
        picked = {
            k: v for k, v in doc.items() if k == AG_GROUP or (isinstance(v, dict) and count_ours(v))
        }
        return AG_GROUP, picked
    if plat.style == "zcode":
        hooks = doc.get("hooks")
        events = hooks.get("events") if isinstance(hooks, dict) else None
        return f"hooks.events.{plat.event}", (events.get(plat.event) if isinstance(events, dict) else None)
    hooks = doc.get("hooks")
    return f"hooks.{plat.event}", (hooks.get(plat.event) if isinstance(hooks, dict) else None)


# Defense in depth.  `plan` no longer prints any line of the owner's config that is not our own entry
# (see plan_view), so these patterns only see our entry and the old command of an entry being updated.
_KEYWORDS = r"(?:api[_-]?key|secret|token|passw(?:or)?d|private[_-]?key|credential|authorization)"
_SECRET_PAIR = re.compile(r'(?i)("[^"]*' + _KEYWORDS + r'[^"]*"\s*:\s*)"(?:[^"\\]|\\.)*"')
_SECRET_KV = re.compile(
    r"(?i)(\b[\w-]*" + _KEYWORDS + r"s?[\w-]*)(['\"]?\s*[:=]\s*)"
    r"((?:(?:bearer|basic|digest|token)\s+)?(?:\"[^\"]*\"|'[^']*'|[^\s,;&'\"]+))"
)
_SECRET_FLAG = re.compile(
    r"(?i)(?<![\w-])(--?[\w-]*(?:passw(?:or)?d|token|secret|api[_-]?key|credential)[\w-]*)(=|\s+)"
    r"(?!-)(\"[^\"]*\"|'[^']*'|\S+)"
)
_USER_PASS = re.compile(r"(?<![\w-])(-u|--user)(\s+|=)(?!-)(\S*:\S+)")
_SECRET_INLINE = re.compile(
    r"(?i)((?:token|secret|passw\w*|api[_-]?key|authorization|bearer)\W{1,4})[A-Za-z0-9_\-./+=]{8,}"
)
_TOKEN_SHAPES = re.compile(
    r"\b(?:(?:sk-|pk-|gh[pousr]_|xox[abprs]-)[A-Za-z0-9_\-]{10,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|[sr]k_(?:live|test)_[A-Za-z0-9]{8,}|pk_(?:live|test)_[A-Za-z0-9]{8,}|glpat-[A-Za-z0-9_-]{16,}"
    r"|A[CK][0-9a-f]{32}\b|AIza[0-9A-Za-z_-]{30,}|AKIA[A-Z0-9]{12,}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,})"
)
_LONG_SECRET = re.compile(r"(?<![\w/.~+%-])[A-Za-z0-9/+]{40}(?![\w/.~+%-])")


def _mask_kv(m: re.Match[str]) -> str:
    if "<redacted>" in m.group(3):
        return m.group(0)
    return f"{m.group(1)}{m.group(2)}<redacted>"


def _mask_flag(m: re.Match[str]) -> str:
    return m.group(0) if "<redacted>" in m.group(3) else f"{m.group(1)}{m.group(2)}<redacted>"


def _mask_long(m: re.Match[str]) -> str:
    """40 characters of base64 alphabet that mix digits and both cases: an AWS secret access key.  Ordinary
    paths and words fail one of the tests."""
    t = m.group(0)
    secret = (
        re.search(r"\d", t)
        and re.search(r"[a-z]", t)
        and re.search(r"[A-Z]", t)
        and t.count("/") <= 3
    )
    return "<redacted>" if secret else t


def redact(line: str) -> str:
    line = _SECRET_PAIR.sub(r'\1"<redacted>"', line)
    line = _SECRET_INLINE.sub(r"\1<redacted>", line)
    line = _SECRET_KV.sub(_mask_kv, line)
    line = _SECRET_FLAG.sub(_mask_flag, line)
    line = _USER_PASS.sub(r"\1\2<redacted>", line)
    line = _TOKEN_SHAPES.sub("<redacted>", line)
    return _LONG_SECRET.sub(_mask_long, line)


_HOOK_KEYS = ("type", "command", "timeout", "statusMessage", "matcher", "failClosed")
_OTHER_HOOK = "(other hook, not shown)"
_OTHER_GROUP = "(other hook group, not shown)"


def _ours_view(hook: dict) -> dict:
    view = {k: hook[k] for k in _HOOK_KEYS if k in hook}
    extra = [k for k in hook if k not in _HOOK_KEYS]
    if extra:
        view["(other keys)"] = f"{len(extra)} not shown"
    return view


def _is_our_hook(h: object) -> bool:
    return isinstance(h, dict) and (is_ours(h.get("command")) or is_claude_file_hook(h.get("command")))


def _hook_list_view(lst: object) -> tuple[object, int]:
    """A list of hook objects with every one that is not ours replaced by a placeholder."""
    if not isinstance(lst, list):
        return None, 0
    out: list = []
    hidden = 0
    for h in lst:
        if _is_our_hook(h):
            out.append(_ours_view(h))
        else:
            out.append(_OTHER_HOOK)
            hidden += 1
    return out, hidden


def plan_view(doc: dict, plat: Platform) -> tuple[str, object, int]:
    """(label, the part of the config this tool edits, number of hooks hidden).  Only OUR entries appear;
    every other hook, group and key is replaced by a placeholder, so a command line that carries a
    credential can never reach the screen, and nothing needs to guess what a credential looks like."""
    label, node = subtree(doc, plat)
    hidden = 0
    if node is None:
        return label, None, 0
    if plat.style in ("claude", "zcode"):
        view: list = []
        for g in node if isinstance(node, list) else []:
            inner = g.get("hooks") if isinstance(g, dict) else None
            if not isinstance(inner, list) or not any(_is_our_hook(h) for h in inner):
                view.append(_OTHER_GROUP)
                hidden += len(inner) if isinstance(inner, list) else 1
                continue
            kept, n = _hook_list_view(inner)
            hidden += n
            gv: dict = {}
            if "matcher" in g:
                gv["matcher"] = g["matcher"]
            gv["hooks"] = kept
            view.append(gv)
        return label, view, hidden
    if plat.style == "cursor":
        kept, hidden = _hook_list_view(node)
        return label, kept, hidden
    groups: dict = {}
    for name, grp in node.items() if isinstance(node, dict) else []:
        if not isinstance(grp, dict):
            continue
        gv = {}
        if "enabled" in grp:
            gv["enabled"] = grp["enabled"]
        lst, n = _hook_list_view(grp.get(plat.event))
        hidden += n
        if lst is not None:
            gv[plat.event] = lst
        other = [k for k in grp if k not in ("enabled", plat.event)]
        if other:
            gv["(other keys)"] = f"{len(other)} not shown"
        groups[name] = gv
    return label, groups, hidden


# --------------------------------------------------------------------------- reading and writing a config


@dataclass
class Loaded:
    path: str  # as named
    real: str  # symlinks resolved
    exists: bool
    raw: bytes
    doc: dict
    indent: object
    ensure_ascii: bool
    trailing_newline: bool
    exact: bool  # the original text equals our re-serialization of it
    mode: int | None
    note: str = ""
    duplicate_keys: list = field(
        default_factory=list
    )  # keys repeated in one object: a rewrite keeps only the last
    lossy_numbers: list = field(default_factory=list)  # number literals a rewrite would change
    unparseable_numbers: list = field(
        default_factory=list
    )  # NaN, Infinity, 1e999: strict JSON parsers reject the file


def _detect_indent(text: str) -> object:
    for line in text.splitlines()[1:]:
        if line[:1] == "\t":
            return "\t"
        stripped = line.lstrip(" ")
        if stripped and len(line) != len(stripped):
            return len(line) - len(stripped)
    return 2


class _Scan:
    """Hooks for json.loads that record what a plain parse would hide.  Nothing is raised: `plan` and `apply`
    refuse on the records (a rewrite would not preserve the file) and `verify` fails only on the numbers a
    platform's own parser would reject, because every JSON parser keeps the last duplicate."""

    def __init__(self) -> None:
        self.duplicates: list[str] = []
        self.lossy: list[str] = []
        self.unparseable: list[str] = []

    def pairs(self, pairs: list) -> dict:
        out: dict = {}
        for k, v in pairs:
            if k in out and k not in self.duplicates:
                self.duplicates.append(k)
            out[k] = v
        return out

    def constant(self, name: str) -> float:
        self.unparseable.append(name)
        return {"NaN": math.nan, "Infinity": math.inf, "-Infinity": -math.inf}.get(name, math.nan)

    def number(self, text: str) -> float:
        try:
            value = float(text)
        except ValueError:
            self.unparseable.append(text)
            return 0.0
        if math.isinf(value) or math.isnan(value):
            self.unparseable.append(text)
            return value
        try:
            same = Decimal(text) == Decimal(repr(value))
        except InvalidOperation:
            same = False
        if not same:
            self.lossy.append(text)
        return value


def _first(items: Sequence[str], n: int = 3) -> str:
    shown = ", ".join(repr(i) for i in items[:n])
    return shown + (f" and {len(items) - n} more" if len(items) > n else "")


def load_config(path: str) -> Loaded:
    """Parse a config file.  Raises Refused when it is not a JSON object, or is a dangling symlink.  A
    missing file is an empty document; an empty or whitespace-only file is treated as {}.  What a rewrite
    would not preserve (duplicate keys, numbers that change value) is recorded on the result."""
    real = os.path.realpath(path)
    if os.path.islink(path) and not os.path.exists(path):
        raise Refused(
            f"{path} is a dangling symlink (-> {os.readlink(path)}); refusing to create files through it"
        )
    if os.path.isdir(real):
        raise Refused(f"{path} is a directory")
    if not os.path.exists(real):
        return Loaded(path, real, False, b"", {}, 2, True, True, True, None)
    try:
        raw = _read_bytes(real)
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise Refused(f"{path} cannot be read as UTF-8 text: {exc}")
    mode = os.stat(real).st_mode & 0o7777
    if not text.strip():
        return Loaded(
            path,
            real,
            True,
            raw,
            {},
            2,
            True,
            True,
            False,
            mode,
            note="file is empty; treated as {}",
        )
    scan = _Scan()
    try:
        doc = json.loads(
            text,
            object_pairs_hook=scan.pairs,
            parse_constant=scan.constant,
            parse_float=scan.number,
        )
    except (ValueError, RecursionError) as exc:
        raise Refused(f"{path} is not valid JSON ({exc}); refusing to touch it")
    if not isinstance(doc, dict):
        raise Refused(f"{path} is JSON but not an object at the top level; refusing to touch it")
    flags = dict(
        duplicate_keys=scan.duplicates,
        lossy_numbers=scan.lossy,
        unparseable_numbers=scan.unparseable,
    )
    indent = _detect_indent(text)
    trailing = text.endswith("\n")
    if not scan.unparseable:
        for ea in (True, False):
            if json.dumps(doc, indent=indent, ensure_ascii=ea) + ("\n" if trailing else "") == text:
                return Loaded(path, real, True, raw, doc, indent, ea, trailing, True, mode, **flags)
    ea = False
    try:  # a lone surrogate cannot be written as raw text: escape instead
        json.dumps(doc, indent=indent, ensure_ascii=False).encode("utf-8")
    except (UnicodeEncodeError, ValueError):
        ea = True
    return Loaded(
        path,
        real,
        True,
        raw,
        doc,
        indent,
        ea,
        trailing,
        False,
        mode,
        note="original formatting does not round-trip; apply re-indents the whole file (content unchanged)",
        **flags,
    )


def dump_config(doc: dict, cfg: Loaded) -> str:
    return json.dumps(doc, indent=cfg.indent, ensure_ascii=cfg.ensure_ascii, allow_nan=False) + (
        "\n" if cfg.trailing_newline else ""
    )


@dataclass
class PlatformPlan:
    platform: Platform
    path: str
    action: str  # add, update, unchanged, skip, refuse, unsupported
    command: str
    reason: str = ""
    diff: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    new_text: str | None = None
    cfg: Loaded | None = None
    link: str | None = None  # "symlink -> <real path>" when the config is reached through a symlink
    hidden: int = 0  # hooks of other owners under the edited event; counted, never printed
    label: str = ""


def _json_lines(obj: object) -> list[str]:
    if obj is None:
        return []
    return json.dumps(obj, indent=2, ensure_ascii=False).splitlines()


def _link_check(
    path: str, home: str, rel: str, follow_symlinks: bool
) -> tuple[str | None, str | None, str | None]:
    """(refusal, write refusal, note) for a config that may be reached through symlinks.  A dangling link
    anywhere between the home and the file is always a refusal: writing would create its target's
    directories.  A path that resolves outside the home is a refusal only for a WRITE, and only without
    `follow_symlinks`; inside the home it is written through."""
    cur = home
    for part in rel.split("/"):
        cur = os.path.join(cur, part)
        if os.path.islink(cur) and not os.path.exists(cur):
            return (
                f"{cur} is a dangling symlink (-> {os.readlink(cur)}); refusing to create files through it",
                None,
                None,
            )
    home_real = os.path.realpath(home)
    real = os.path.realpath(path)
    if real == os.path.join(home_real, *rel.split("/")):
        return None, None, None
    outside = None
    if not _is_within(real, home_real) and not follow_symlinks:
        outside = f"{path} resolves to {real}, outside {home_real}; pass --follow-symlinks to write through it"
    return None, outside, f"symlink -> {real}"


def _switch_warnings(doc: dict) -> list[str]:
    """Settings in a config that make a platform ignore every hook, or the guard turn itself off."""
    name = guard_switch()[0]
    out: list[str] = []
    if doc.get("disableAllHooks") is True:
        out.append(
            "the file has disableAllHooks: true, so the platform runs NO hooks and the guard is inert"
        )
    env = doc.get("env")
    if isinstance(env, dict) and name in env and _is_off(env[name]):
        out.append(
            f"the env block sets {name}={env[name]!r}, the guard's kill switch, so the guard is off for every command"
        )
    return out


def plan_platform(plat: Platform, paths: Paths, *, follow_symlinks: bool = False) -> PlatformPlan:
    """Read-only: what `apply PLATFORM` would do, with a unified diff of the hooks this tool edits.  The diff
    shows only our own entry; other hooks are counted and elided."""
    path = config_path(paths, plat)
    cmd = hook_command(paths, plat.fmt, plat.seat)
    if plat.kind == "plugin":
        if plat.key == "opencode":
            op = plan_opencode(paths, follow_symlinks=follow_symlinks)
            # `action` is the worst need of every config root on the host (the account's own and each other engine's),
            # and the reason names the roots that refuse, or the account's own when nothing is installed.
            reason = "; ".join(
                f"{r.root.tag}{r.reason}" for r in op.roots if r.state == "refuse"
            ) or (op.reason if op.action == "skip" else "")
            return PlatformPlan(plat, op.config, op.action, op.entry, reason, notes=list(op.notes))
        return PlatformPlan(
            plat,
            paths.muse_bundle,
            "unsupported",
            cmd,
            "takes hooks from a plugin bundle, not from a config file; `plan muse` shows it and "
            "`apply tools` writes it.  No config file is edited",
        )
    if plat.kind == "bundle":
        if plat.key == "copilot":
            cp = plan_copilot(paths, follow_symlinks=follow_symlinks)
            act = {
                "new": "add",
                "stale": "update",
                "current": "unchanged",
                "skip": "skip",
                "refuse": "refuse",
            }[cp.state]
            return PlatformPlan(plat, cp.path, act, cp.command, cp.reason, notes=list(cp.notes))
        mp = plan_minimax(paths, follow_symlinks=follow_symlinks)
        act = {
            "new": "add",
            "stale": "update",
            "current": "unchanged",
            "skip": "skip",
            "refuse": "refuse",
        }[mp.state]
        return PlatformPlan(plat, mp.bundle, act, mp.command, mp.reason, notes=list(mp.notes))
    if not plat.supported:
        reason = (
            FX_BLOCKER + "; nothing is written"
            if plat.key == "fx"
            else "no verified hook surface; nothing is written"
        )
        return PlatformPlan(plat, path, "unsupported", cmd, reason)
    if not os.path.isdir(os.path.join(paths.home, *plat.platform_dir.split("/"))):
        return PlatformPlan(
            plat,
            path,
            "skip",
            cmd,
            f"~/{plat.platform_dir} does not exist (platform not installed)",
        )
    refusal, outside, link = _link_check(path, paths.home, plat.config_rel, follow_symlinks)
    if refusal:
        return PlatformPlan(plat, path, "refuse", cmd, refusal)
    try:
        cfg = load_config(path)
        new_doc, action, notes = merge_document(cfg.doc, plat, cmd)
        if plat.key == "claude":
            # The file guard is its own group in the same file, so one plan writes both, once.
            new_doc, file_action, file_notes = merge_claude_files(new_doc, claude_file_hook_command(paths))
            action = _combine_actions(action, file_action)
            notes.extend(file_notes)
        elif plat.key == "zcode":
            # Z Code keeps the file guard in the same file,  in a group of its own,  so one plan writes both.
            new_doc, file_action, file_notes = merge_zcode_files(
                new_doc, zcode_file_hook_command(paths, plat.seat)
            )
            action = _combine_actions(action, file_action)
            notes.extend(file_notes)
    except Refused as exc:
        return PlatformPlan(plat, path, "refuse", cmd, str(exc))
    if action != "unchanged":
        # Writing is what these checks protect, so a file that is already right is never refused for them.
        if outside:
            return PlatformPlan(plat, path, "refuse", cmd, outside, link=link)
        if cfg.unparseable_numbers:
            return PlatformPlan(
                plat,
                path,
                "refuse",
                cmd,
                f"{path} holds numbers JSON cannot represent ({_first(cfg.unparseable_numbers)}); "
                "strict parsers reject the file and a rewrite would change them; fix the file first",
            )
        if cfg.duplicate_keys:
            return PlatformPlan(
                plat,
                path,
                "refuse",
                cmd,
                f"{path} has duplicate key(s) {_first(cfg.duplicate_keys)} in one object; a rewrite "
                "would silently keep only the last value; fix the file first",
            )
        if cfg.lossy_numbers:
            return PlatformPlan(
                plat,
                path,
                "refuse",
                cmd,
                f"{path} holds number(s) a rewrite would change ({_first(cfg.lossy_numbers)}); "
                "refusing to touch it",
            )
        if cfg.exists and cfg.mode is not None and not cfg.mode & 0o200:
            return PlatformPlan(
                plat,
                path,
                "refuse",
                cmd,
                f"{path} is read-only (mode {cfg.mode:04o}); not overriding the owner's choice",
            )
        parent = os.path.dirname(cfg.real)
        if os.path.isdir(parent) and not os.access(parent, os.W_OK | os.X_OK):
            return PlatformPlan(
                plat, path, "refuse", cmd, f"the directory {parent} is not writable"
            )
    new_text = dump_config(new_doc, cfg)
    try:
        new_text.encode("utf-8")
    except UnicodeEncodeError:
        return PlatformPlan(
            plat, path, "refuse", cmd, f"the merged document for {path} cannot be encoded as UTF-8"
        )
    if cfg.note:
        notes.append(cfg.note)
    notes.extend("WARNING: " + w for w in _switch_warnings(new_doc))
    if plat.key == "codex" and action == "updated":
        notes.append(
            "the existing Codex trust record for this hook is stale after this change; review and "
            "re-trust it with /hooks in Codex"
        )
    label, before, hidden = plan_view(cfg.doc, plat)
    _label, after, _h = plan_view(new_doc, plat)
    diff: list[str] = []
    if action != "unchanged":
        diff = [
            redact(ln)
            for ln in difflib.unified_diff(
                _json_lines(before),
                _json_lines(after),
                fromfile=f"{path} {label} (current)",
                tofile=f"{path} {label} (after apply)",
                n=3,
                lineterm="",
            )
        ]
    act = {"added": "add", "updated": "update", "unchanged": "unchanged"}[action]
    return PlatformPlan(
        plat,
        path,
        act,
        cmd,
        diff=diff,
        notes=notes,
        new_text=new_text,
        cfg=cfg,
        link=link,
        hidden=hidden,
        label=label,
    )


# --------------------------------------------------------------------------- apply: tools


@dataclass
class Result:
    target: str
    status: str  # added, updated, unchanged, installed, skipped, refused, failed, unsupported
    detail: str = ""
    backup: str | None = None

    @property
    def ok(self) -> bool:
        return self.status in ("added", "updated", "unchanged", "installed")

    def line(self) -> str:
        return f"{self.status.upper():<10} {self.target:<12} {self.detail}".rstrip()


@dataclass(frozen=True)
class SwapOutcome:
    installed: bool
    backup: str | None = None
    problem: str = ""
    cleanup_stage: bool = False


def _path_inode(path: str) -> tuple[int, int] | None:
    """Return a name's inode without following links; unknown errors fail closed."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return (-1, -1)
    return (info.st_dev, info.st_ino)


def _failed_swap_state(
    stage: str,
    final: str,
    staged_inode: tuple[int, int],
    old_inode: tuple[int, int] | None,
) -> tuple[str, bool, str | None]:
    """Classify an exception by actual names, retaining any possible old backup."""
    live, staged = _path_inode(final), _path_inode(stage)
    if old_inode is not None and live == staged_inode and staged == old_inode:
        return "live=new; stage=old backup", False, stage
    if old_inode is None and live == staged_inode and staged is None:
        return "live=new; no old backup", False, None
    if old_inode is not None and live == old_inode and staged == staged_inode:
        return "live=old; stage=new staged tree", True, None
    if old_inode is None and live is None and staged == staged_inode:
        return "live=missing; stage=new staged tree", True, None
    return "live=unknown; stage=retained for inspection", False, None


def _directory_fingerprint(root: str) -> str:
    """Bind managed bytes, paths, modes and ownership before and after an exchange.

    Python may create package bytecode while either tree is live.  Like
    scan_stable, treat only the real fleet_lanes/__pycache__ directory as
    generated data; a symlink at that name remains part of the fingerprint.
    """
    digest = hashlib.sha256()
    for base, dirs, files in os.walk(root, followlinks=False):
        if os.path.relpath(base, root) == PACKAGE:
            dirs[:] = [
                name for name in dirs
                if name != "__pycache__" or os.path.islink(os.path.join(base, name))
            ]
        dirs.sort()
        files.sort()
        for name in [".", *dirs, *files]:
            path = base if name == "." else os.path.join(base, name)
            relative = os.path.relpath(path, root).encode("utf-8")
            info = os.lstat(path)
            digest.update(relative + b"\0")
            digest.update(
                f"{info.st_mode:o}:{info.st_uid}:{info.st_gid}\n".encode("ascii")
            )
            if stat.S_ISLNK(info.st_mode):
                digest.update(os.fsencode(os.readlink(path)))
            elif stat.S_ISREG(info.st_mode):
                with open(path, "rb") as source:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        digest.update(chunk)
    return digest.hexdigest()


def _fsync_directory(path: str) -> None:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_tree(root: str) -> None:
    """Make both trees' contents durable before the name exchange."""
    directories: list[str] = []
    for base, dirs, files in os.walk(root, followlinks=False):
        directories.append(base)
        for name in files:
            path = os.path.join(base, name)
            if not stat.S_ISREG(os.lstat(path).st_mode):
                # Existing generated directories may hold foreign entries when
                # --replace-extra is explicit. Their parent directory fsync
                # covers each name, and no link is followed.
                continue
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    for directory in reversed(directories):
        _fsync_directory(directory)


def _native_exchange(left: str, right: str) -> None:
    """One shared atomic-exchange primitive; unsupported hosts never use two renames."""
    functions = {
        "linux": ("renameat2", 2),
        "darwin": ("renamex_np", 2),
    }
    entry = functions.get(sys.platform)
    if entry is None:
        raise Refused("atomic directory exchange is unavailable on this platform")
    library = ctypes.CDLL(None, use_errno=True)
    native = getattr(library, entry[0], None)
    if native is None:
        raise Refused(f"atomic directory exchange API {entry[0]} is unavailable")
    if sys.platform == "linux":
        native.argtypes = (
            ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint
        )
        args = (-100, os.fsencode(left), -100, os.fsencode(right), entry[1])
    else:
        native.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        args = (os.fsencode(left), os.fsencode(right), entry[1])
    native.restype = ctypes.c_int
    if native(*args) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), left, right)


def _probe_exchange(stage_parent: str, final_parent: str) -> None:
    """Prove swap behavior on this filesystem before touching an active hook path."""
    if os.stat(stage_parent).st_dev != os.stat(final_parent).st_dev:
        raise Refused("atomic directory exchange requires one filesystem")
    with tempfile.TemporaryDirectory(prefix=".exchange-probe-", dir=stage_parent) as first:
        with tempfile.TemporaryDirectory(prefix=".exchange-probe-", dir=final_parent) as second:
            with open(os.path.join(first, "first"), "wb") as target:
                target.write(b"first")
            with open(os.path.join(second, "second"), "wb") as target:
                target.write(b"second")
            try:
                _native_exchange(first, second)
            except (OSError, Refused) as exc:
                raise Refused(f"atomic directory exchange is unsupported: {exc}") from exc
            if not (
                os.path.isfile(os.path.join(first, "second"))
                and os.path.isfile(os.path.join(second, "first"))
            ):
                raise Refused("atomic directory exchange did not preserve both directories")


def _backup_container(path: str) -> str:
    """A real, owner-only container for the stage that becomes the old-tree backup."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        raise Refused(f"cannot create owner-only backup directory {path}: {exc}") from exc
    else:
        # A setgid shared-volume parent can add mode bits despite mkdir's requested mode.
        try:
            os.chmod(path, 0o700)
        except OSError as exc:
            raise Refused(f"cannot tighten backup directory {path}: {exc}") from exc
    if os.path.islink(path) or not os.path.isdir(path):
        raise Refused(f"{path} is not a real backup directory")
    info = os.lstat(path)
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise Refused(f"{path} is not an owner-only backup directory")
    return path


def _swap_dir(stage: str, final: str) -> SwapOutcome:
    """Keep the active name present, and turn the staged name into a durable old-tree backup."""
    stage_parent, final_parent = os.path.dirname(stage), os.path.dirname(final)
    staged = os.stat(stage)
    if not os.path.lexists(final):
        try:
            _fsync_tree(stage)
            _fsync_directory(stage_parent)
        except OSError as exc:
            raise Refused(f"first-install preflight fsync failed: {exc}") from exc
        try:
            os.rename(stage, final)  # one atomic rename for a first install
        except OSError as exc:
            return SwapOutcome(False, problem=f"first-install rename failed: {exc}", cleanup_stage=True)
        try:
            _fsync_directory(final_parent)
        except OSError as exc:
            return SwapOutcome(True, problem=f"live=new; parent fsync failed: {exc}")
        return SwapOutcome(True)
    if os.path.islink(final) or not os.path.isdir(final):
        raise Refused("active package is not a real directory")
    old = os.stat(final)
    if old.st_dev != staged.st_dev:
        raise Refused("active package and stage are on different filesystems")
    # A stage starts 0700. Preserve the active directory's access and ownership at its stable name.
    try:
        if (staged.st_uid, staged.st_gid) != (old.st_uid, old.st_gid):
            os.chown(stage, old.st_uid, old.st_gid)
        os.chmod(stage, stat.S_IMODE(old.st_mode))
    except OSError as exc:
        raise Refused(f"cannot preserve active directory ownership or mode: {exc}") from exc
    before_old = _directory_fingerprint(final)
    before_new = _directory_fingerprint(stage)
    _probe_exchange(stage_parent, final_parent)
    try:
        _fsync_tree(stage)
        _fsync_tree(final)
        _fsync_directory(stage_parent)
        _fsync_directory(final_parent)
    except OSError as exc:
        raise Refused(f"directory exchange preflight fsync failed: {exc}") from exc
    if (
        (os.stat(final).st_dev, os.stat(final).st_ino) != (old.st_dev, old.st_ino)
        or _directory_fingerprint(final) != before_old
    ):
        raise Refused("active package changed before atomic exchange")
    try:
        _native_exchange(stage, final)
    except (OSError, Refused) as exc:
        live = os.stat(final)
        if (live.st_dev, live.st_ino) == (old.st_dev, old.st_ino):
            return SwapOutcome(False, problem=f"live=old; exchange failed: {exc}", cleanup_stage=True)
        if (live.st_dev, live.st_ino) == (staged.st_dev, staged.st_ino):
            return SwapOutcome(True, backup=stage, problem=f"live=new; exchange reported failure: {exc}")
        return SwapOutcome(False, backup=stage, problem=f"live=unknown; exchange reported failure: {exc}")
    problems = []
    try:
        live = os.stat(final)
        backup = os.stat(stage)
        if (live.st_dev, live.st_ino) != (staged.st_dev, staged.st_ino):
            problems.append("live package inode is not the staged inode")
        if (backup.st_dev, backup.st_ino) != (old.st_dev, old.st_ino):
            problems.append("backup inode is not the old package inode")
        if _directory_fingerprint(final) != before_new:
            problems.append("live package bytes, modes or ownership changed")
        if _directory_fingerprint(stage) != before_old:
            problems.append("old backup bytes, modes or ownership changed")
    except (OSError, Refused) as exc:
        problems.append(f"post-exchange fingerprint failed: {exc}")
    for parent in dict.fromkeys((stage_parent, final_parent)):
        try:
            _fsync_directory(parent)
        except OSError as exc:
            problems.append(f"parent fsync failed: {exc}")
    return SwapOutcome(True, backup=stage, problem=("live=new; " + "; ".join(problems)) if problems else "")


def probe_formats() -> list[tuple[str, str]]:
    """(--format, payload shape) of every supported platform, once each.  The staging probes run all of
    them, so a copy whose output is broken for ANY platform is never swapped in."""
    out: list[tuple[str, str]] = []
    for plat in PLATFORMS.values():
        if (plat.supported or plat.kind in ("plugin", "block", "bundle")) and (
            plat.fmt,
            plat.shape,
        ) not in out:
            out.append((plat.fmt, plat.shape))
    return out


def fleet_probe_formats() -> list[tuple[str, str]]:
    """(--format, payload shape) of every harness that runs fleet-guard-hook."""
    out: list[tuple[str, str]] = []
    for plat in PLATFORMS.values():
        if plat.kind in ("plugin", "block", "bundle") and (plat.fmt, plat.shape) not in out:
            out.append((plat.fmt, plat.shape))
    return out


def apply_tools(
    src: Source,
    paths: Paths,
    *,
    timeout: float = PROBE_TIMEOUT_S,
    minimal_path: bool = True,
    probes: bool = True,
    emit: Callable[[str], None] = lambda s: None,
    replace_extra: bool = False,
    git_shim_link: bool = True,
) -> Result:
    """Stage and probe first; exchange an existing package without removing its active path.

    The stage becomes an owner-only, retained backup of the old tree. An unsupported exchange
    refuses before changing an active hook path. A first install needs only one rename.

    The git shim link (`<home>/.local/bin/git`, see USER_BIN_REL) is made after the copy is in
    place, and also on a run that finds the copy current, because the link is what puts the shim on
    PATH.  `git_shim_link` false (`--no-git-shim-link`) makes and replaces nothing there.
    """
    try:
        if os.path.realpath(src.scripts_dir) == os.path.realpath(paths.stable):
            raise Refused(
                "the source is the stable dir itself; run this from a checkout of origin/main"
            )
        plan = plan_tools(src, paths, replace_extra=replace_extra)
        if plan.problems:
            raise Refused("; ".join(plan.problems))
        files = build_files(src, paths)
    except Refused as exc:
        return Result("tools", "refused", str(exc))
    lane_text = plan.lane_shim_text
    runnable = all(
        os.access(p, os.X_OK)
        for p in (
            paths.hook_shim,
            paths.fleet_shim,
            os.path.join(paths.stable, MINIMAX_HOOK_NAME),
            paths.claude_file_shim,
            paths.muse_seat,
            paths.muse_wrapper,
        )
    )
    if (
        plan.state == "current"
        and plan.lane_shim_state in ("same", "skipped", "foreign")
        and runnable
    ):
        return Result(
            "tools",
            "unchanged",
            f"{paths.stable} is current (sha {plan.sha[:12]})"
            + _git_shim_link_note(paths, plan, enabled=git_shim_link),
        )
    os.makedirs(paths.apps_dir, exist_ok=True)
    os.makedirs(os.path.dirname(paths.stable), exist_ok=True)
    backup_root: str | None = None
    created_backup_root = False
    if os.path.isdir(paths.stable):
        backup_root = os.path.join(
            os.path.dirname(paths.stable), f".{os.path.basename(paths.stable)}-backups"
        )
        created_backup_root = not os.path.lexists(backup_root)
        try:
            _backup_container(backup_root)
        except Refused as exc:
            return Result("tools", "refused", str(exc))
    stage = tempfile.mkdtemp(
        prefix="backup-" if backup_root else ".lane-tools-stage-",
        dir=backup_root or os.path.dirname(paths.stable),
    )
    swap_prepared = False
    try:
        _write_tree(stage, files)
        if probes:
            staged_cmd = shlex.quote(os.path.join(stage, HOOK_NAME))
            bad: list[Check] = []
            for fmt, shape in probe_formats():
                got = probe_command(
                    f"{staged_cmd} --format {fmt}",
                    target="staged",
                    fmt=fmt,
                    shape=shape,
                    home=paths.home,
                    timeout=timeout,
                    minimal_path=minimal_path,
                )
                bad.extend(c for c in got if c.status == "FAIL")
            staged_fleet = shlex.quote(os.path.join(stage, FLEET_HOOK_NAME))
            for fmt, shape in fleet_probe_formats():
                got = probe_command(
                    f"{staged_fleet} --format {fmt}",
                    target="staged-fleet",
                    fmt=fmt,
                    shape=shape,
                    home=paths.home,
                    timeout=timeout,
                    minimal_path=minimal_path,
                    secret=True,
                )
                bad.extend(c for c in got if c.status == "FAIL")
            staged_mm = shlex.quote(os.path.join(stage, MINIMAX_HOOK_NAME))
            bad.extend(
                c
                for c in probe_minimax_files(
                    staged_mm,
                    paths.home,
                    os.path.join(stage, REGISTRY_NAME),
                    timeout,
                    minimal_path,
                    source_registry=src.registry,
                    volume=_baked_volume(os.path.join(stage, MINIMAX_HOOK_NAME)),
                )
                if c.status == "FAIL"
            )
            # MM has its own adapter, so the shared shell probes above prove nothing for it.  Probe
            # the staged copy with compatible (Bash) and native (bash) shell payloads, including
            # secret denials, or a broken decide() shell branch could be swapped in and fail open.
            for shape in ("claude", "muse"):
                bad.extend(
                    c
                    for c in probe_command(
                        staged_mm,
                        target="staged-mm",
                        fmt="claude",
                        shape=shape,
                        home=paths.home,
                        timeout=timeout,
                        minimal_path=minimal_path,
                        secret=True,
                    )
                    if c.status == "FAIL"
                )
            # Claude Code's file guard has its own adapter too:  prove the staged copy denies and allows the file
            # payloads, or a broken file_guard could be swapped in and fail open.
            staged_claude = os.path.join(stage, CLAUDE_FILE_HOOK_NAME)
            bad.extend(
                c
                for c in probe_claude_files(
                    shlex.quote(staged_claude),
                    paths.home,
                    os.path.join(stage, REGISTRY_NAME),
                    timeout,
                    minimal_path,
                    source_registry=src.registry,
                    volume=_baked_volume(staged_claude),
                )
                if c.status == "FAIL"
            )
            if bad:
                for c in bad:
                    emit(c.line())
                raise Refused(
                    "the staged copy failed its own probes; the installed copy was not touched"
                )
        shutil.rmtree(
            os.path.join(stage, PACKAGE, "__pycache__"), ignore_errors=True
        )  # probes wrote it with the stage path
        staged_inode = _path_inode(stage)
        old_inode = _path_inode(paths.stable)
        if staged_inode is None or staged_inode == (-1, -1) or old_inode == (-1, -1):
            raise Refused("cannot identify stage and active directory before swap")
        swap_prepared = True
        outcome = _swap_dir(stage, paths.stable)
        if not outcome.installed:
            if outcome.cleanup_stage:
                shutil.rmtree(stage, ignore_errors=True)
            if created_backup_root and backup_root:
                try:
                    os.rmdir(backup_root)
                except OSError:
                    pass
            return Result("tools", "failed", outcome.problem, outcome.backup)
        if outcome.problem:
            return Result(
                "tools",
                "failed",
                outcome.problem + (f"; old backup {outcome.backup}" if outcome.backup else ""),
                outcome.backup,
            )
    except Refused as exc:
        shutil.rmtree(stage, ignore_errors=True)
        if created_backup_root and backup_root:
            try:
                os.rmdir(backup_root)
            except OSError:
                pass
        return Result("tools", "refused", str(exc))
    except BaseException as exc:
        state, cleanup_stage, backup = (
            _failed_swap_state(stage, paths.stable, staged_inode, old_inode)
            if swap_prepared else ("swap not attempted", True, None)
        )
        if cleanup_stage:
            shutil.rmtree(stage, ignore_errors=True)
            if created_backup_root and backup_root:
                try:
                    os.rmdir(backup_root)
                except OSError:
                    pass
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        return Result(
            "tools", "failed",
            f"unexpected swap error; {state}; stage path {stage}: {type(exc).__name__}: {exc}",
            backup,
        )
    extra = ""
    try:
        if plan.lane_shim_state == "foreign":
            extra = f"; lane shim NOT written: {paths.lane_shim} is {plan.lane_detail}, left alone"
        elif lane_text is not None:
            atomic_write(paths.lane_shim, lane_text.encode("utf-8"), 0o755)
            extra = f"; lane shim {paths.lane_shim}"
        elif plan.lane_shim_state == "stale":
            os.unlink(paths.lane_shim)
            extra = "; removed a stale lane shim (this install has no lane.py)"
        else:
            extra = f"; no lane shim (the package has no {LANE_MODULE} yet)"
    except OSError as exc:
        return Result(
            "tools", "failed",
            f"live=new; stable dir installed, but the lane shim failed: {exc}"
            + (f"; old backup {outcome.backup}" if outcome.backup else ""),
            outcome.backup,
        )
    # The stable copy is in place, so its git shim can be linked onto PATH (a copy that ships none links nothing).
    extra += _git_shim_link_note(paths, plan, enabled=git_shim_link)
    for w in plan.warnings:
        extra += f"; WARNING {w}"
    return Result(
        "tools", "installed", f"{paths.stable} sha {plan.sha[:12]}, {len(files)} files{extra}"
        + (f"; old backup {outcome.backup}" if outcome.backup else ""),
        outcome.backup,
    )


# --------------------------------------------------------------------------- apply: platforms


def _reread_matches(real: str, raw: bytes, existed: bool) -> bool:
    try:
        now = _read_bytes(real) if os.path.exists(real) else None
    except OSError:
        return False
    return now == raw if existed else now is None


def _makedirs_private(dirpath: str) -> None:
    """Create `dirpath` (and parents) owner-only, refusing a symlinked final component.

    A config directory the fleet writes credentials into must not be created with the
    process umask's permissions,  and `os.makedirs` follows a symlink at the target,  so
    the link is refused here rather than written through.  Every level this call creates
    is 0700,  because `os.makedirs` gives its intermediate levels the umask's default.
    `exist_ok=True` keeps an existing directory's own permissions:  only a directory this
    call creates is 0700.
    """
    if os.path.islink(dirpath):
        raise OSError(f"{dirpath} is a symlink; not creating a directory through it")
    missing = []
    current = dirpath
    while current and not os.path.isdir(current):
        missing.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    for level in reversed(missing):
        try:
            os.mkdir(level, 0o700)
        except FileExistsError:
            pass
    if os.path.islink(dirpath):
        raise OSError(f"{dirpath} is a symlink; not creating a directory through it")


# The lock files live in the fleet's own state directory,  never beside the file they
# guard,  so a lock never appears in a platform's home as a file this tool does not own.
LOCK_DIR_REL = ".local/state/fleet-lanes/locks"

# The fleet's own directory inside the shared state directory.  The state directory and
# the levels above it are shared with other applications,  so they keep the permissions a
# plain mkdir gives them;  only the fleet's own levels below this one are owner-only.
FLEET_STATE_DIR_REL = ".local/state/fleet-lanes"


def _is_fleet_private_level(home: str, level: str) -> bool:
    """True when this level is the fleet's own and may be created owner-only."""
    private_root = os.path.join(home, *FLEET_STATE_DIR_REL.split("/"))
    return level == private_root or level.startswith(private_root + os.sep)


@contextlib.contextmanager
def _target_lock(home: str, *targets: str):
    """Hold an exclusive lock over the targets for the whole check-and-write.

    The re-read that guards against a concurrent edit runs outside any lock,  so two
    installers can both pass the check and the second write then erases the first.
    The lock is taken before the re-read and released after the last write,  its
    validation and its rollback,  so the check and the write are one unit.
    """
    directory = os.path.join(home, *LOCK_DIR_REL.split("/"))
    missing = []
    current = directory
    while current and not os.path.isdir(current):
        missing.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    for level in reversed(missing):
        try:
            # A shared level keeps the permissions a plain mkdir gives it,  so the
            # state directory other applications share is never locked down here.
            if _is_fleet_private_level(home, level):
                os.mkdir(level, 0o700)
            else:
                os.mkdir(level)
        except FileExistsError:
            pass
    handles = []
    try:
        for target in sorted(set(targets)):
            name = hashlib.sha256(target.encode("utf-8")).hexdigest()[:16] + ".lock"
            handle = open(os.path.join(directory, name), "a+")
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            handles.append(handle)
        yield
    finally:
        for handle in handles:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()


def _make_backup(real: str, raw: bytes, mode: int | None, stamp: str) -> str:
    for n in range(1000):
        name = f"{real}.{BACKUP_TAG}-{stamp}" + (f"-{n}" if n else "")
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(
                name, BACKUP_MODE
            )  # owner-only whatever the original's mode (a settings file may hold a token)
        except BaseException:
            try:
                os.unlink(name)
            except OSError:
                pass
            raise
        return name
    raise OSError("could not find a free backup name")


def _zcode_seat_note(plat_key: str, paths: Paths) -> str:
    """Apply the Bash-tool seat default and shape its Result-detail note.  Called only AFTER the hooks
    config has landed (see apply_platform):  a refusal or failure at this point must not roll the hooks
    write back, so the Result keeps the hooks status and the note names what is present and what is
    still pending, which is the file's convention for post-write report-only failures."""
    if plat_key != "zcode":
        return ""
    seat = apply_zcode_seat_default(paths)
    if not seat.ok:
        # "failed" is not "not written":  the shims land before the profile, so a failed step can
        # leave a live partial set, and the note must not tell the operator the disk is clean.
        if seat.status == "failed":
            return f"; seat default partly written: {seat.detail}"
        return f"; seat default not written: {seat.detail}"
    if seat.status == "installed":
        return f"; seat default installed: {seat.detail}"
    return ""


def apply_platform(
    plat: Platform,
    paths: Paths,
    *,
    now: Callable[[], float] = time.time,
    timeout: float = PROBE_TIMEOUT_S,
    minimal_path: bool = True,
    shim_proven: bool = False,
    follow_symlinks: bool = False,
    dsh_bin: str | None = None,
    check_dsh: bool = True,
    check_kimi: bool = True,
) -> Result:
    """Merge the hook into the platform's config, but only if the installed shim passes the probes for this
    platform's own format right now.  The `apply` command never sets `shim_proven` (it skips those probes):
    `apply tools` proves a staged copy, and an `unchanged` tools result proves nothing about this run.  Only
    callers that have just proven the shim themselves (the self-test, the tests) pass it."""
    if plat.key == "fx":
        return Result(
            plat.key,
            "skipped",
            FX_BLOCKER
            + "; no file was written.  Merge the compensating control from `plan fx` by hand "
            "only after Jay approves it",
        )
    if plat.kind == "plugin":
        if plat.key == "opencode":
            return apply_opencode(
                paths,
                now=now,
                timeout=timeout,
                minimal_path=minimal_path,
                shim_proven=shim_proven,
                follow_symlinks=follow_symlinks,
            )
        return apply_muse(paths)
    if plat.kind == "block":
        return apply_block(
            plat,
            paths,
            now=now,
            timeout=timeout,
            minimal_path=minimal_path,
            dsh_bin=dsh_bin,
            check_dsh=check_dsh,
            check_kimi=check_kimi,
        )
    if plat.kind == "bundle":
        if plat.key == "copilot":
            return apply_copilot(
                paths,
                now=now,
                timeout=timeout,
                minimal_path=minimal_path,
                shim_proven=shim_proven,
                follow_symlinks=follow_symlinks,
            )
        return apply_minimax(
            paths,
            timeout=timeout,
            minimal_path=minimal_path,
            shim_proven=shim_proven,
            follow_symlinks=follow_symlinks,
        )
    plan = plan_platform(plat, paths, follow_symlinks=follow_symlinks)
    if plan.action == "unsupported":
        return Result(plat.key, "unsupported", plan.reason)
    if plan.action == "skip":
        return Result(plat.key, "skipped", plan.reason)
    if plan.action == "refuse":
        return Result(plat.key, "refused", plan.reason)
    if not shim_proven:
        if not (os.path.isfile(paths.hook_shim) and os.access(paths.hook_shim, os.X_OK)):
            return Result(
                plat.key,
                "refused",
                f"the hook shim {paths.hook_shim} is missing or not executable; run `apply tools` first",
            )
        checks = probe_command(
            plan.command,
            target=plat.key,
            fmt=plat.fmt,
            shape=plat.shape,
            home=paths.home,
            timeout=timeout,
            minimal_path=minimal_path,
        )
        bad = [c for c in checks if c.status == "FAIL"]
        if bad:
            return Result(
                plat.key,
                "refused",
                "the installed hook shim fails its probes, so it will not be wired in: "
                + bad[0].detail,
            )
        if plat.key in ("claude", "zcode"):
            if not (os.path.isfile(paths.claude_file_shim) and os.access(paths.claude_file_shim, os.X_OK)):
                return Result(
                    plat.key,
                    "refused",
                    f"the file-guard shim {paths.claude_file_shim} is missing or not executable; run `apply tools` first",
                )
            file_command = (
                claude_file_hook_command(paths)
                if plat.key == "claude"
                else zcode_file_hook_command(paths, plat.seat)
            )
            bad = [
                c
                for c in probe_claude_files(
                    file_command,
                    paths.home,
                    paths.registry,
                    timeout,
                    minimal_path,
                    volume=_baked_volume(paths.claude_file_shim),
                    target=plat.key,
                )
                if c.status == "FAIL"
            ]
            if bad:
                return Result(
                    plat.key,
                    "refused",
                    "the installed file-guard shim fails its probes, so it will not be wired in: "
                    + bad[0].detail,
                )
    if plan.action == "unchanged":
        # The hooks config is already on disk, so the seat default may follow it (same contract as the
        # written path below:  the seat default is applied only once the hooks config is present).
        note = "".join("; " + n for n in plan.notes)
        return Result(plat.key, "unchanged", f"{plan.path} already has the hook{note}{_zcode_seat_note(plat.key, paths)}")
    cfg = plan.cfg
    assert cfg is not None and plan.new_text is not None
    # Self-checks on the document we are about to write.
    try:
        reparsed = json.loads(plan.new_text)
    except ValueError as exc:
        return Result(
            plat.key, "refused", f"the merged document does not serialize to valid JSON: {exc}"
        )
    found = locate(reparsed, plat)
    if len(found) < 1 or found[0].command != plan.command or found[0].problems:
        return Result(
            plat.key,
            "refused",
            "the merged document does not hold the hook where the platform reads it",
        )
    if plat.key == "claude" and not _claude_files_ok(reparsed, paths):
        return Result(
            plat.key,
            "refused",
            "the merged document does not hold the file-guard hook where Claude Code reads it",
        )
    if plan.action == "add" and not _is_extension(cfg.doc, reparsed):
        return Result(
            plat.key, "refused", "internal check failed: the merge would change existing content"
        )
    real = cfg.real
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now()))
    backup: str | None = None
    try:
        os.makedirs(os.path.dirname(real), exist_ok=True)
        if cfg.exists:
            backup = _make_backup(real, cfg.raw, cfg.mode, stamp)
        if not _reread_matches(real, cfg.raw, cfg.exists):
            if backup:
                os.unlink(backup)
            return Result(
                plat.key,
                "failed",
                f"{plan.path} changed while it was being merged; nothing written, retry",
            )
        atomic_write(
            real, plan.new_text.encode("utf-8"), cfg.mode if cfg.mode is not None else plat.new_mode
        )
    except OSError as exc:
        return Result(
            plat.key, "failed", f"{plan.path} not changed: {type(exc).__name__}: {exc}", backup
        )
    # Validate what is on disk now; put the original back if it is not what we meant to write.
    try:
        after = json.loads(_read_bytes(real).decode("utf-8"))
        ok = bool(locate(after, plat)) and locate(after, plat)[0].command == plan.command
        if ok and plat.key == "claude":
            ok = _claude_files_ok(after, paths)
    except (OSError, ValueError):
        ok = False
    if not ok:
        try:
            if cfg.exists:
                atomic_write(real, cfg.raw, cfg.mode if cfg.mode is not None else plat.new_mode)
            else:
                os.unlink(real)
        except OSError:
            pass
        return Result(
            plat.key,
            "failed",
            f"{plan.path} failed validation after the write; the original was restored",
            backup,
        )
    detail = f"{plan.path}" + (f" (backup {backup})" if backup else " (new file)")
    if plan.notes:
        detail += "; " + "; ".join(plan.notes)
    # The seat default travels with the zcode platform, but only from here:  every gate and the write
    # itself can still refuse or fail the hooks config, and a refusal before this point must leave
    # nothing of the seat default on disk, while a seat-default refusal or failure after it is
    # reported in the detail without rolling the hooks write back.
    detail += _zcode_seat_note(plat.key, paths)
    return Result(plat.key, "added" if plan.action == "add" else "updated", detail, backup)


# --------------------------------------------------------------------------- verify


def verify_tools(
    paths: Paths, *, timeout: float = PROBE_TIMEOUT_S, git_shim_link: bool = True
) -> list[Check]:
    """Health of the stable dir and the shims.  The guard quietly falls back to built-in rows when the
    registry is missing, so the probes alone would not notice.  The last row is the git shim link
    (`<home>/.local/bin/git`):  SKIP when `git_shim_link` is false, and no row at all for a stable copy that
    ships no git shim."""
    out: list[Check] = []
    t = "tools"
    if not os.path.isdir(paths.stable):
        return [Check(t, "stable-dir", "FAIL", f"{paths.stable} does not exist; run `apply tools`")]
    out.append(Check(t, "stable-dir", "PASS", paths.stable))
    try:
        ver = parse_version(_read_bytes(paths.version).decode("utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        ver = {}
        out.append(Check(t, "VERSION", "FAIL", f"{paths.version}: {exc}"))
    else:
        out.append(
            Check(
                t,
                "VERSION",
                "PASS" if ver.get("tree") else "FAIL",
                f"sha={ver.get('sha', '?')[:12]} package={ver.get('package', '?')} files={ver.get('files', '?')}",
            )
        )
    try:
        have = read_tree(paths.stable)
    except OSError as exc:
        have = {}
        out.append(Check(t, "files", "FAIL", f"cannot read {paths.stable}: {exc}"))
    else:
        body = {k: v for k, v in have.items() if k != VERSION_NAME}
        gone = [m for m in REQUIRED_MODULES if f"{PACKAGE}/{m}" not in body]
        if gone:
            out.append(Check(t, "files", "FAIL", "missing required modules: " + ", ".join(gone)))
        elif ver.get("tree") and tree_digest(body) != ver["tree"]:
            out.append(
                Check(
                    t,
                    "files",
                    "FAIL",
                    "the files no longer match VERSION's tree digest (modified, added or removed)",
                )
            )
        else:
            out.append(Check(t, "files", "PASS", f"{len(body)} files match the VERSION digest"))
    try:
        reg = json.loads(_read_bytes(paths.registry).decode("utf-8"))
        good = isinstance(reg, dict) and bool(reg.get("apps")) and bool(reg.get("seats"))
        out.append(
            Check(
                t,
                REGISTRY_NAME,
                "PASS" if good else "FAIL",
                "parses and has apps and seats" if good else "parses but has no apps or seats",
            )
        )
    except (OSError, ValueError) as exc:
        out.append(Check(t, REGISTRY_NAME, "FAIL", f"{paths.registry}: {exc}"))
    facts = read_guard_facts(paths.stable)
    out.append(
        _check_shim(
            t,
            HOOK_NAME,
            paths.hook_shim,
            _shim_renderings(functools.partial(render_hook_shim, facts), paths.hook_shim),
        )
    )
    if facts.words:
        out.append(
            Check(
                t,
                "prefilter",
                "PASS",
                f"{len(facts.words)} trigger words, {len(facts.lookalikes)} non-ASCII "
                "lookalikes and the \\u escape, all from the installed guard.py",
            )
        )
    else:
        out.append(
            Check(
                t,
                "prefilter",
                "WARN",
                "; ".join(facts.problems) or "the installed guard has no trigger words",
            )
        )
    out.append(
        _check_shim(
            t,
            FLEET_HOOK_NAME,
            paths.fleet_shim,
            _shim_renderings(functools.partial(render_fleet_hook_shim, facts), paths.fleet_shim),
        )
    )
    out.append(
        _check_shim(
            t,
            MINIMAX_HOOK_NAME,
            os.path.join(paths.stable, MINIMAX_HOOK_NAME),
            _shim_renderings(render_minimax_hook_shim, os.path.join(paths.stable, MINIMAX_HOOK_NAME)),
        )
    )
    out.append(
        _check_shim(
            t,
            CLAUDE_FILE_HOOK_NAME,
            paths.claude_file_shim,
            _shim_renderings(render_claude_file_hook_shim, paths.claude_file_shim),
        )
    )
    if f"{PACKAGE}/{SECRET_GUARD_MODULE}" in have:
        out.append(
            Check(
                t, "secret guard", "PASS", f"{PACKAGE}/{SECRET_GUARD_MODULE} is in the stable copy"
            )
        )
    else:
        out.append(
            Check(
                t,
                "secret guard",
                "FAIL",
                f"{PACKAGE}/{SECRET_GUARD_MODULE} is missing, so fleet-guard-hook "
                "would run the lane guard alone; re-run `apply tools`",
            )
        )
    if (
        f"{PACKAGE}/{LANE_MODULE}" in have
        and os.path.lexists(paths.lane_shim)
        and not (
            os.path.isfile(paths.lane_shim)
            and not os.path.islink(paths.lane_shim)
            and _is_generated(paths.lane_shim)
        )
    ):
        out.append(
            Check(
                t,
                LANE_NAME,
                "WARN",
                f"{paths.lane_shim} is {describe_foreign(paths.lane_shim)}; left alone, "
                "so `lane` there is NOT the stable copy",
            )
        )
    elif f"{PACKAGE}/{LANE_MODULE}" in have:
        c = _check_shim(t, LANE_NAME, paths.lane_shim, render_lane_shim(paths.stable))
        out.append(c)
        if c.status == "PASS":
            res = run_shell(
                f"{shlex.quote(paths.lane_shim)} --help", b"", probe_env(paths.home, None), timeout
            )
            ok = res.returncode == 0 and not res.timed_out
            out.append(
                Check(
                    t,
                    "lane --help",
                    "PASS" if ok else "FAIL",
                    f"exit={res.returncode} stdout={_brief(res.stdout, 120)}"
                    + (f" stderr={_brief(res.stderr, 200)}" if res.stderr else "")
                    + ("; timed out" if res.timed_out else ""),
                )
            )
    else:
        out.append(
            Check(
                t,
                LANE_NAME,
                "WARN",
                f"no {LANE_MODULE} in the stable copy yet, so there is no lane shim",
            )
        )
    link_check = _git_shim_link_check(paths, enabled=git_shim_link)
    if link_check is not None:
        out.append(link_check)
    return out


_BAKED_VOLUME_RE = re.compile(r'^if \[ -z "\$_lg_vol" \]; then _lg_vol=(.*); fi$', re.MULTILINE)


def _baked_volume(path: str) -> str:
    """The volume the installed shim carries as its default, "" when it carries none.

    The volume is host configuration and it is baked in when the shim is generated, so a verify that runs
    in an environment the install did not see must not call a correct install stale.
    """
    try:
        text = _read_bytes(path).decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    match = _BAKED_VOLUME_RE.search(text)
    if not match:
        return ""
    try:
        parts = shlex.split(match.group(1))
    except ValueError:
        return ""
    return parts[0] if parts else ""


def _shim_renderings(render: Callable[..., str], path: str) -> tuple:
    """The renderings an installed hook shim may be:  the one this environment would write, the one with no
    volume at all, and the one with the volume the install baked in."""
    return tuple(
        render(volume=volume) for volume in ("", server_volume() or "", _baked_volume(path))
    )


def _check_shim(target: str, name: str, path: str, expected: str | Sequence[str]) -> Check:
    """Is the installed shim the one this tool writes?  `expected` may name more than one rendering:  a shim
    carries the host's volume as a default, and a verify that runs in an environment the install did not see
    (no FLEET_SERVER_VOLUME) must not call a correct install stale."""
    if not os.path.isfile(path):
        return Check(target, f"shim {name}", "FAIL", f"{path} is missing")
    mode = os.stat(path).st_mode
    if not (mode & 0o111) or not os.access(path, os.X_OK):
        return Check(
            target, f"shim {name}", "FAIL", f"{path} is not executable (mode {mode & 0o777:o})"
        )
    wanted = {expected.encode("utf-8")} if isinstance(expected, str) else {
        e.encode("utf-8") for e in expected
    }
    try:
        if _read_bytes(path) not in wanted:
            return Check(
                target,
                f"shim {name}",
                "FAIL",
                f"{path} differs from what this install_tools writes; re-run `apply tools`",
            )
    except OSError as exc:
        return Check(target, f"shim {name}", "FAIL", f"{path}: {exc}")
    return Check(target, f"shim {name}", "PASS", f"{path} executable, content current")


def _toml_value(text: str) -> str:
    """The value text of a TOML line, comment stripped.  Enough for the true/false switches read here."""
    return re.split(r"\s#", text.strip() + " ", maxsplit=1)[0].strip()


def _toml_name(text: str) -> str:
    return re.sub(r"""["'\s]""", "", text)


def toml_features_hooks(text: str) -> str | None:
    """The raw value of `hooks` in config.toml's [features] table, or None when it is not set.  Reads
    `[features]` then `hooks = V`, the dotted `features.hooks = V` and the inline `features = { hooks = V }`.
    A small line scanner, not a TOML parser (3.9 has none); a multi-line string that looks like a table
    header would fool it, which a Codex config does not contain."""
    table = ""
    found: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        head = re.match(r"^\[\[?\s*([^\]]*?)\s*\]\]?\s*(?:#.*)?$", line)
        if head:
            table = _toml_name(head.group(1))
            continue
        kv = re.match(r"""^([A-Za-z0-9_.\-"'\s]+?)\s*=\s*(.*)$""", line)
        if not kv:
            continue
        key = _toml_name(kv.group(1))
        full = f"{table}.{key}" if table else key
        if full == "features.hooks":
            found = _toml_value(kv.group(2))
        elif full == "features":
            inline = re.search(r"\bhooks\s*=\s*([^\s,}#]+)", kv.group(2))
            if inline:
                found = inline.group(1)
    return found


def _codex_checks(paths: Paths, cfg_path: str, entry: Entry) -> list[Check]:
    """Would Codex run the hook?  The feature flag in config.toml must not be off, and the hook needs a trust
    record.  The record's hash is NOT recomputed (how Codex computes it is UNVERIFIED), so a record is a
    WARN at best, and `--strict` therefore always fails for codex until the owner has trusted the hook."""
    toml = os.path.join(paths.home, ".codex", "config.toml")
    key = f"{cfg_path}:pre_tool_use:{entry.group_index}:{entry.hook_index}"
    header = f'[hooks.state."{key}"]'
    try:
        text = _read_bytes(toml).decode("utf-8", "replace")
    except OSError:
        return [
            Check(
                "codex",
                "trust",
                "WARN",
                f"cannot read {toml}; Codex trust is UNVERIFIED (review the hook with /hooks)",
            )
        ]
    out: list[Check] = []
    flag = toml_features_hooks(text)
    if flag is not None and flag != "true":
        out.append(
            Check(
                "codex",
                "features",
                "FAIL",
                f"{toml} sets [features] hooks = {flag}, so Codex ignores hooks.json and the hook never runs",
            )
        )
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if ln.strip() == header:
            for body in lines[i + 1 :]:
                if body.lstrip().startswith("["):
                    break
                if re.match(r'\s*trusted_hash\s*=\s*"sha256:[0-9a-f]+"', body):
                    out.append(
                        Check(
                            "codex",
                            "trust",
                            "WARN",
                            "config.toml has a hooks.state record for this hook, but its hash is UNCHECKED: "
                            "an edited or stale hook would show the same record.  Confirm with /hooks in Codex",
                        )
                    )
                    return out
            break
    out.append(
        Check(
            "codex",
            "trust",
            "WARN",
            f"NOT TRUSTED YET: no hooks.state record for {key}.  Codex re-trusts by hash after an edit, so review "
            "the hook with /hooks in Codex.  Until then it is probably inactive (UNVERIFIED)",
        )
    )
    return out


def verify_platform(
    plat: Platform, paths: Paths, *, timeout: float = PROBE_TIMEOUT_S, minimal_path: bool = True
) -> list[Check]:
    """Take the hook command back out of the platform's config file and run it against the deny and
    allow payloads, then check that the platform will actually run it: no disableAllHooks, no kill switch
    in the config's env block (or, as a warning, in the caller's environment), and for Codex the feature
    flag and the trust record.  Finds the entry through the same event and matcher accessors the merge uses."""
    t = plat.key
    if plat.key == "fx":
        if not os.path.isdir(os.path.join(paths.home, *plat.platform_dir.split("/"))):
            return [
                Check(
                    t,
                    "platform",
                    "SKIP",
                    f"~/{plat.platform_dir} does not exist (platform not installed)",
                )
            ]
        return [Check(t, "platform", "FAIL", FX_BLOCKER)]
    if plat.kind == "plugin":
        if plat.key == "opencode":
            return verify_opencode(paths, timeout=timeout, minimal_path=minimal_path)
        return verify_muse(paths, timeout=timeout, minimal_path=minimal_path)
    if plat.kind == "block":
        return verify_block(plat, paths, timeout=timeout, minimal_path=minimal_path)
    if plat.kind == "bundle":
        if plat.key == "copilot":
            # Copilot CLI is a supported platform,  but its platform dir may be absent until it has run.  The
            # per-platform verifier SKIPs that case,  and the dispatch must reach it
            # rather than answer FAIL for a platform that is simply not installed.
            return verify_copilot(paths, timeout=timeout, minimal_path=minimal_path)
        return verify_minimax(paths, timeout=timeout, minimal_path=minimal_path)
    if not plat.supported:
        return [
            Check(
                t,
                "platform",
                "FAIL",
                "UNSUPPORTED: no verified hook surface, so there is nothing to verify",
            )
        ]
    path = config_path(paths, plat)
    if not os.path.isdir(os.path.join(paths.home, *plat.platform_dir.split("/"))):
        return [
            Check(
                t,
                "platform",
                "SKIP",
                f"~/{plat.platform_dir} does not exist (platform not installed)",
            )
        ]
    if not os.path.exists(os.path.realpath(path)):
        return [Check(t, "config", "FAIL", f"{path} does not exist; no hook installed")]
    try:
        cfg = load_config(path)
        entries = locate(cfg.doc, plat)
    except Refused as exc:
        return [Check(t, "config", "FAIL", str(exc))]
    if cfg.unparseable_numbers:
        return [
            Check(
                t,
                "config",
                "FAIL",
                f"{path} holds numbers JSON cannot represent ({_first(cfg.unparseable_numbers)}); "
                "the platform's JSON parser rejects the whole file, so no hook runs",
            )
        ]
    elsewhere = count_ours(cfg.doc) - len(entries)
    if not entries:
        hint = (
            f"; {elsewhere} {HOOK_NAME} command(s) sit elsewhere in the file, where the platform does not gate "
            f"tool calls on them"
            if elsewhere > 0
            else ""
        )
        return [
            Check(t, "config", "FAIL", f"no {HOOK_NAME} hook under {plat.event} in {path}{hint}")
        ]
    out: list[Check] = []
    for idx, e in enumerate(entries):
        label = "entry" if len(entries) == 1 else f"entry#{idx + 1}"
        if e.problems:
            out.append(Check(t, label, "FAIL", f"{e.where}: " + "; ".join(e.problems)))
            continue
        out.append(Check(t, label, "PASS", f"{e.where} command={e.command}"))
        out.extend(
            probe_command(
                e.command,
                target=t,
                fmt=plat.fmt,
                shape=plat.shape,
                home=paths.home,
                timeout=timeout,
                minimal_path=minimal_path,
            )
        )
    if elsewhere > 0:
        out.append(
            Check(
                t,
                "stray",
                "WARN",
                f"{elsewhere} more {HOOK_NAME} command(s) in the file are outside {plat.event} and do nothing",
            )
        )
    if plat.config_rel == ".claude/settings.json":
        group = entries[0].group
        if group is not None and group.get("matcher") != CLAUDE_MATCHER:
            out.append(
                Check(
                    t,
                    "matcher",
                    "WARN",
                    f"the hook's group matcher is {group.get('matcher')!r}, not {CLAUDE_MATCHER!r}:  Agent, EnterWorktree and the "
                    "other shells are not gated, so `isolation block` does nothing on this host",
                )
            )
    if plat.key == "claude":
        out.extend(verify_claude_files(cfg.doc, paths, path, timeout=timeout, minimal_path=minimal_path))
    elif plat.key == "zcode":
        out.extend(verify_zcode_files(cfg.doc, paths, path, timeout=timeout, minimal_path=minimal_path))
        out.extend(verify_zcode_seat_default(paths))
    for problem in _switch_warnings(cfg.doc):
        out.append(
            Check(
                t,
                "hook-switch",
                "FAIL",
                f"{path}: {problem}; the probes above run the command directly, "
                "so they cannot see this",
            )
        )
    name, _off = guard_switch()
    if _is_off(os.environ.get(name, "")):
        out.append(
            Check(
                t,
                "guard-switch-env",
                "WARN",
                f"{name}={os.environ.get(name)!r} is set in the environment this command runs in: the probes "
                "scrub it, but an agent started from this environment gets a guard that is off",
            )
        )
    if plat.key == "codex" and entries and entries[0].group_index is not None:
        out.extend(
            _codex_checks(paths, os.path.join(paths.home, ".codex", "hooks.json"), entries[0])
        )
    return out


# --------------------------------------------------------------------------- Claude Code: the file guard


def probe_claude_files(
    command: str,
    home: str,
    registry: str,
    timeout: float,
    minimal_path: bool = True,
    source_registry: str | None = None,
    volume: str = "",
    target: str = "claude",
) -> list[Check]:
    """Run Claude Code's file payloads through `command` (the file-guard shim) and check each answer.

    Denied:  Read, Edit, MultiEdit and NotebookEdit of a path under ~/.secrets, a Read of ~/.env, and a Write
    into the first registered integration tree.  Allowed (empty stdout and stderr):  a Read and a Write of a
    public path in the home, and a Read inside the integration tree (Claude sessions open there).  A deny must be
    the Claude PreToolUse shape and name the "Claude" label;  an answer that blames a missing secret table or
    registry is a failure, because the policy behind it is not there.  `volume` is the one the shim carries, so
    the integration path is the one the guard watches (see _guard_code_root).  Nothing is created:  the hook is
    only handed the path as text.
    """
    try:
        tree = registry_tree(registry)
    except Refused as exc:
        detail = str(exc)
        if source_registry and source_registry != registry:
            detail = f"{detail}; source registry: {source_registry}"
        return [Check(target, "registry-tree", "FAIL", detail)]
    out: list[Check] = []
    for vname, vpath in _variants(minimal_path):
        env = probe_env(home, vpath)
        root_env = dict(env)
        if volume and not (root_env.get(ENV_SERVER_VOLUME) or "").strip():
            root_env[ENV_SERVER_VOLUME] = volume
        integration = os.path.join(host_code_root(home, root_env), tree, "probe-placeholder")
        secret = os.path.join(home, ".secrets", "probe-placeholder")
        public = os.path.join(home, "public-placeholder")
        for tool, field_name, path, deny in (
            ("Read", "file_path", secret, True),
            ("Read", "file_path", os.path.join(home, ".env"), True),
            ("Write", "file_path", integration, True),
            ("Edit", "file_path", secret, True),
            ("ApplyPatch", "file_path", secret, True),
            ("MultiEdit", "file_path", secret, True),
            ("NotebookEdit", "notebook_path", secret + ".ipynb", True),
            ("Read", "file_path", integration, False),
            ("Read", "file_path", public, False),
            ("Write", "file_path", public, False),
        ):
            payload = {
                "session_id": "lane-verify",
                "hook_event_name": "PreToolUse",
                "tool_name": tool,
                "tool_input": {field_name: path},
                "cwd": home,
            }
            res = run_shell(command, json.dumps(payload).encode("utf-8"), env, timeout)
            problem = res.error or (f"timed out after {timeout:g}s" if res.timed_out else None)
            if not problem and res.returncode != 0:
                problem = f"exit {res.returncode}, expected 0"
            if not problem:
                problem = (
                    check_deny_output("claude", res.stdout, "Claude")
                    if deny
                    else ("unexpected output" if res.stdout.strip() or res.stderr.strip() else None)
                )
            missing = [s.decode("ascii") for s in (b"SECRET_FILE_PATTERNS", b"FLEET_APPS_JSON") if s in res.stdout]
            if not problem and missing:
                problem = "required file policy is unavailable or invalid: " + ", ".join(missing)
            where = "integration" if path == integration else os.path.basename(path)
            out.append(
                Check(
                    target,
                    f"{tool}/{where}/{'deny' if deny else 'allow'}/{vname}",
                    "FAIL" if problem else "PASS",
                    (f"{problem}; " if problem else "") + f"exit={res.returncode} stdout={_brief(res.stdout)}",
                )
            )
    return out


def zcode_file_hook_command(paths: Paths, seat: str = "") -> str:
    """The exact string written into the Z Code file-guard group.

    It takes no --format:  the deny is Claude's,  which is the shape Z Code delivers.  The seat is in the
    command,  because the Z Code runtime has no settings env block to put it in,  and it is a default the
    session's own seat beats (see seat_prefix).
    """
    command = shlex.quote(paths.claude_file_shim)
    return f"{seat_prefix(seat)} {command}" if seat else command


def locate_zcode_files(doc: dict) -> list[Entry]:
    """The Z Code file-guard entries under hooks.events.PreToolUse,  with the problems that stop Z Code from
    sending every file tool to them (a matcher that misses one,  a hook type that is not `command`)."""
    plat = PLATFORMS["zcode"]
    hooks = doc.get("hooks")
    if hooks is None:
        return []
    if not isinstance(hooks, dict):
        raise ShapeError("'hooks' is not an object")
    events = hooks.get("events")
    if events is None:
        return []
    if not isinstance(events, dict):
        raise ShapeError("'hooks.events' is not an object")
    groups = events.get(plat.event)
    if groups is None:
        return []
    if not isinstance(groups, list):
        raise ShapeError(f"'hooks.events.{plat.event}' is not a list")
    out: list[Entry] = []
    for gi, group in enumerate(groups):
        if not isinstance(group, dict):
            continue
        inner = group.get("hooks")
        if not isinstance(inner, list):
            continue
        for hi, hook in enumerate(inner):
            if not (isinstance(hook, dict) and is_claude_file_hook(hook.get("command"))):
                continue
            problems: list[str] = []
            missed = [t for t in ZCODE_FILE_TOOLS if not _matcher_gates(group.get("matcher"), t)]
            if missed:
                problems.append(f"matcher {group.get('matcher')!r} never matches {', '.join(missed)}")
            if hook.get("type", "command") != "command":
                problems.append(f"hook type is {hook.get('type')!r}, not 'command'")
            out.append(
                Entry(
                    hook["command"],
                    f"hooks.events.{plat.event}[{gi}].hooks[{hi}]",
                    problems,
                    hook,
                    group,
                    gi,
                    hi,
                )
            )
    return out


def zcode_unreadable_groups(doc: dict) -> list[str]:
    """The paths of the Z Code hook groups the parser could not read.

    A group that is not an object,  or one whose 'hooks' is not a list,  cannot show an entry,  so it is
    skipped rather than refused:  a third-party group the fleet does not own must not block the fleet's
    own hook update.  The paths are reported,  because a file guard hidden in such a group would be
    invisible to the installer.
    """
    plat = PLATFORMS["zcode"]
    hooks = doc.get("hooks")
    if not isinstance(hooks, dict):
        return []
    events = hooks.get("events")
    if not isinstance(events, dict):
        return []
    groups = events.get(plat.event)
    if not isinstance(groups, list):
        return []
    out: list[str] = []
    for gi, group in enumerate(groups):
        if not isinstance(group, dict):
            out.append(f"hooks.events.{plat.event}[{gi}]")
        elif not isinstance(group.get("hooks"), list):
            out.append(f"hooks.events.{plat.event}[{gi}].hooks")
    return out


def merge_zcode_files(doc: dict, command: str) -> tuple[dict, str, list[str]]:
    """(new document, action, notes) for the Z Code file-guard group.  action is added, updated or unchanged.  It
    appends its own group (ZCODE_FILE_MATCHER) or corrects its own entry,  and never touches another hook."""
    new = copy.deepcopy(doc)
    entries = locate_zcode_files(new)
    notes: list[str] = []
    unreadable = zcode_unreadable_groups(new)
    if unreadable:
        notes.append(
            f"{len(unreadable)} group(s) under hooks.events.PreToolUse could not be read "
            f"({', '.join(unreadable)}), so a file guard in one of them would be invisible here"
        )
    if entries:
        first = entries[0]
        changed = False
        if first.holder.get("command") != command:
            first.holder["command"] = command
            notes.append("file-guard hook command updated to the current path and seat")
            changed = True
        if first.group is not None and first.group.get("matcher") != ZCODE_FILE_MATCHER:
            if len(first.group.get("hooks") or ()) == 1:
                first.group["matcher"] = ZCODE_FILE_MATCHER
                notes.append(f"file-guard group matcher set to {ZCODE_FILE_MATCHER}")
                changed = True
            elif first.problems:
                notes.append(
                    f"file-guard group matcher left at {first.group.get('matcher')!r}, because the group is shared:  "
                    "fix it by hand"
                )
        if len(entries) > 1:
            notes.append(
                f"{len(entries) - 1} duplicate {CLAUDE_FILE_HOOK_NAME} entr{'y' if len(entries) == 2 else 'ies'} left in place"
            )
        return new, ("updated" if changed else "unchanged"), notes
    hooks = new.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ShapeError("'hooks' is not an object")
    events = hooks.setdefault("events", {})
    if not isinstance(events, dict):
        raise ShapeError("'hooks.events' is not an object")
    groups = events.setdefault(PLATFORMS["zcode"].event, [])
    groups.append(
        {
            "matcher": ZCODE_FILE_MATCHER,
            "hooks": [
                {
                    "type": "command",
                    "command": command,
                    "timeout": CLAUDE_FILE_HOOK_TIMEOUT_S,
                }
            ],
        }
    )
    return new, "added", notes


def verify_zcode_files(
    doc: dict, paths: Paths, path: str, *, timeout: float = PROBE_TIMEOUT_S, minimal_path: bool = True
) -> list[Check]:
    """The file-guard group of ~/.zcode/cli/config.json:  present, a matcher that sends every file tool, the
    current command with the seat in it,  and a command that denies and allows what it must."""
    t = "zcode"
    try:
        entries = locate_zcode_files(doc)
    except Refused as exc:
        return [Check(t, "file-guard", "FAIL", str(exc))]
    unreadable = zcode_unreadable_groups(doc)
    if unreadable:
        out_unreadable = [
            Check(
                t,
                "unreadable groups",
                "WARN",
                f"{len(unreadable)} group(s) under hooks.events.PreToolUse could not be read "
                f"({', '.join(unreadable)}), so a file guard in one of them would be invisible to this check",
            )
        ]
    else:
        out_unreadable = []
    if not entries:
        return out_unreadable + [
            Check(
                t,
                "file-guard",
                "FAIL",
                f"no {CLAUDE_FILE_HOOK_NAME} hook under hooks.events.PreToolUse in {path}, so Read, Write, Edit, "
                "MultiEdit, NotebookEdit and ApplyPatch are not guarded; run `apply zcode`",
            )
        ]
    out: list[Check] = list(out_unreadable)
    want = zcode_file_hook_command(paths, PLATFORMS["zcode"].seat)
    for idx, entry in enumerate(entries):
        label = "file-guard" if len(entries) == 1 else f"file-guard#{idx + 1}"
        if entry.problems:
            out.append(Check(t, label, "FAIL", f"{entry.where}: " + "; ".join(entry.problems)))
            continue
        matcher = entry.group.get("matcher") if entry.group else None
        if entry.command != want:
            out.append(
                Check(
                    t,
                    label,
                    "FAIL" if len(entries) > 1 else "WARN",
                    f"{entry.where} runs {entry.command}, not this install's {want}; re-run `apply zcode`"
                    + ("" if len(entries) == 1 else " and remove the stale entry by hand"),
                )
            )
        else:
            out.append(Check(t, label, "PASS", f"{entry.where} matcher={matcher!r}"))
    if len(entries) > 1 and all(e.command == want and not e.problems for e in entries):
        out.append(
            Check(t, "file-guard duplicates", "WARN", f"{len(entries) - 1} duplicate {CLAUDE_FILE_HOOK_NAME} entries")
        )
    commands = list(dict.fromkeys(e.command for e in entries if not e.problems))
    if len(commands) > 2:
        stale = [c for c in commands if c != want]
        commands = ([want] if want in commands else []) + stale[: 2 - (want in commands)]
    for command in commands:
        try:
            out.extend(
                probe_claude_files(
                    command,
                    paths.home,
                    paths.registry,
                    timeout,
                    minimal_path,
                    volume=_baked_volume(paths.claude_file_shim),
                    target=t,
                )
            )
        except Refused as exc:
            out.append(Check(t, "file-guard probes", "FAIL", str(exc)))
    return out


def verify_claude_files(
    doc: dict, paths: Paths, path: str, *, timeout: float = PROBE_TIMEOUT_S, minimal_path: bool = True
) -> list[Check]:
    """The file-guard group of ~/.claude/settings.json:  present, a matcher that sends every file tool, the current
    command, and a command that denies and allows what it must (probe_claude_files)."""
    t = "claude"
    try:
        entries = locate_claude_files(doc)
    except Refused as exc:
        return [Check(t, "file-guard", "FAIL", str(exc))]
    if not entries:
        return [
            Check(
                t,
                "file-guard",
                "FAIL",
                f"no {CLAUDE_FILE_HOOK_NAME} hook under PreToolUse in {path}, so Read, Write, Edit, MultiEdit and "
                "NotebookEdit are not guarded; run `apply claude`",
            )
        ]
    # Claude Code runs every entry it finds, so every entry is checked and every distinct command is probed:  a
    # stale or narrow duplicate is a FAIL even when the first entry is current.  An exact duplicate of the current
    # entry runs the same command twice, which is only a WARN.
    out: list[Check] = []
    want = claude_file_hook_command(paths)
    for idx, entry in enumerate(entries):
        label = "file-guard" if len(entries) == 1 else f"file-guard#{idx + 1}"
        if entry.problems:
            out.append(Check(t, label, "FAIL", f"{entry.where}: " + "; ".join(entry.problems)))
            continue
        matcher = entry.group.get("matcher") if entry.group else None
        if entry.command != want:
            out.append(
                Check(
                    t,
                    label,
                    "FAIL" if len(entries) > 1 else "WARN",
                    f"{entry.where} runs {entry.command}, not this install's {want}; re-run `apply claude`"
                    + ("" if len(entries) == 1 else " and remove the stale entry by hand"),
                )
            )
        else:
            out.append(Check(t, label, "PASS", f"{entry.where} matcher={matcher!r}"))
    if len(entries) > 1 and all(e.command == want and not e.problems for e in entries):
        out.append(
            Check(t, "file-guard duplicates", "WARN", f"{len(entries) - 1} duplicate {CLAUDE_FILE_HOOK_NAME} entries")
        )
    # Probe the current command and at most one stale one:  every stale entry already FAILs above, and a settings
    # file bloated with stale entries must not turn verify into N full probe matrices.
    commands = list(dict.fromkeys(e.command for e in entries if not e.problems))
    if len(commands) > 2:
        stale = [c for c in commands if c != want]
        commands = ([want] if want in commands else []) + stale[: 2 - (want in commands)]
    for command in commands:
        try:
            out.extend(
                probe_claude_files(
                    command,
                    paths.home,
                    paths.registry,
                    timeout,
                    minimal_path,
                    volume=_baked_volume(paths.claude_file_shim),
                    target=t,
                )
            )
        except Refused as exc:
            out.append(Check(t, "file-guard probes", "FAIL", str(exc)))
    return out


# --------------------------------------------------------------------------- Muse Code: plan, apply, verify


@dataclass
class MusePlan:
    stable: str
    bundle: str
    state: str  # new (no file yet), current, stale
    files: list[FileStatus]
    manifest_text: str
    wrapper_text: str
    seat_text: str
    actions: list[str]
    warnings: list[str]


def _muse_expected(stable: str, facts: GuardFacts) -> dict[str, str]:
    return {
        MUSE_SEAT_NAME: render_muse_seat(),
        MUSE_MANIFEST: render_muse_manifest(stable),
        MUSE_WRAPPER: render_muse_wrapper(stable, facts),
    }


def _read_regular(path: str) -> bytes | None:
    """The bytes of a regular, non-symlink file, or None."""
    try:
        if os.path.islink(path) or not os.path.isfile(path):
            return None
        return _read_bytes(path)
    except OSError:
        return None


def plan_muse(src: Source, paths: Paths) -> MusePlan:
    """Read-only: what `apply tools` writes for Muse Code (the plugin bundle and the seat shim), compared with what
    the stable dir holds now, plus the OWNER ACTIONS that come after.  Nothing here runs muse or reads its config."""
    facts = read_guard_facts(src.scripts_dir)
    want = _muse_expected(paths.stable, facts)
    statuses: list[FileStatus] = []
    for rel, text in want.items():
        have = _read_regular(os.path.join(paths.stable, *rel.split("/")))
        statuses.append(
            FileStatus(
                rel,
                "new" if have is None else ("same" if have == text.encode("utf-8") else "changed"),
            )
        )
    if all(s.status == "new" for s in statuses):
        state = "new"
    else:
        state = "current" if all(s.status == "same" for s in statuses) else "stale"
    return MusePlan(
        stable=paths.stable,
        bundle=paths.muse_bundle,
        state=state,
        files=statuses,
        manifest_text=want[MUSE_MANIFEST],
        wrapper_text=want[MUSE_WRAPPER],
        seat_text=want[MUSE_SEAT_NAME],
        actions=muse_owner_actions(paths),
        warnings=list(facts.problems),
    )


def apply_muse(paths: Paths) -> Result:
    """The library half of `apply muse`: the bundle and the seat shim are part of the stable copy that
    `apply_tools` swaps in atomically (the command line runs that first), so this writes nothing.  It checks that
    the installed ones are the current ones and returns the verdict the owner actions hang on.  It never runs muse
    and never edits Muse's config.  (The command line's `apply muse` then runs the muse verify unless --no-verify,
    and that runs `muse plugins validate`; see verify_muse.)"""
    facts = read_guard_facts(paths.stable)
    for rel, text in _muse_expected(paths.stable, facts).items():
        full = os.path.join(paths.stable, *rel.split("/"))
        have = _read_regular(full)
        if have is None:
            return Result(
                "muse",
                "refused",
                f"{full} is missing; run `apply tools` first (it writes the plugin bundle)",
            )
        if have != text.encode("utf-8"):
            return Result(
                "muse",
                "refused",
                f"{full} is not what this install_tools writes; run `apply tools` to refresh the stable copy",
            )
        if rel in (MUSE_SEAT_NAME, MUSE_WRAPPER) and not os.access(full, os.X_OK):
            return Result("muse", "refused", f"{full} is not executable; run `apply tools`")
    return Result(
        "muse",
        "unchanged",
        f"plugin bundle {paths.muse_bundle} is current; the stable copy holds everything "
        "this tool writes for Muse.  OWNER ACTIONS follow (yours to run; this tool "
        "never installs or approves the plugin)",
    )


def _probe_integration_dir(registry_path: str) -> str:
    """One integration directory name from the registry `verify` checks, for the file-write probe:
    the first app's `codeDir` (else its repo name).  "" when the registry names none; the registry
    check already fails then, so the probe case is skipped rather than probed against a guess."""
    try:
        reg = json.loads(_read_bytes(registry_path).decode("utf-8"))
    except Exception:
        return ""
    apps = reg.get("apps") if isinstance(reg, dict) else None
    for app in apps or []:
        if isinstance(app, dict):
            for key in ("codeDir", "repo"):
                value = app.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return ""


def _muse_cases(integration_dir: str) -> list[tuple[str, dict, bool, str]]:
    """(check name, hook payload, must deny, text the deny reason must hold).  The payloads a Muse hook runner could
    send: its shell tool in lower case, the same tool spelled Bash, a `ps` (the secret guard's rule), two tools that
    are not shell calls (one of them carrying the denied command as plain text, which must never be judged as a
    command), and its file tools: a write into the human integration tree (denied by its target), a write to
    /tmp (allowed by its target), and a read of a secret-bearing path (denied)."""
    cwd = "/"
    return [
        ("deny/hook-env", probe_payload("muse", DENY_COMMAND, cwd), True, DENY_MARKER),
        (
            "deny-Bash/hook-env",
            dict(probe_payload("muse", DENY_COMMAND, cwd), tool_name="Bash"),
            True,
            DENY_MARKER,
        ),
        (
            "secret/hook-env",
            probe_payload("muse", SECRET_DENY_COMMAND, cwd),
            True,
            SECRET_DENY_MARKER,
        ),
        ("allow/hook-env", probe_payload("muse", ALLOW_COMMAND, cwd), False, ""),
        (
            "other-tool/hook-env",
            {
                "hook_event_name": "PreToolUse",
                "session_id": "lane-verify",
                "cwd": cwd,
                "tool_name": "write",
                "tool_input": {"file_path": "/tmp/notes.md", "content": DENY_COMMAND},
            },
            False,
            "",
        ),
        (
            "other-tool-ps/hook-env",
            {
                "hook_event_name": "PreToolUse",
                "session_id": "lane-verify",
                "cwd": cwd,
                "tool_name": "write",
                "tool_input": {"file_path": "/tmp/notes.md", "content": SECRET_DENY_COMMAND},
            },
            False,
            "",
        ),
        *(
            [
                (
                    "file-write-integration/hook-env",
                    {
                        "hook_event_name": "PreToolUse",
                        "session_id": "lane-verify",
                        "cwd": cwd,
                        "tool_name": "muse.write_file",
                        "tool_input": {"path": f"~/Code/{integration_dir}/lane-verify-probe.txt"},
                    },
                    True,
                    "integration tree",
                )
            ]
            if integration_dir
            else []
        ),
        (
            "file-write-tmp/hook-env",
            {
                "hook_event_name": "PreToolUse",
                "session_id": "lane-verify",
                "cwd": cwd,
                "tool_name": "write_file",
                "tool_input": {"path": "/tmp/lane-verify-probe.txt"},
            },
            False,
            "",
        ),
        (
            "file-read-secret/hook-env",
            {
                "hook_event_name": "PreToolUse",
                "session_id": "lane-verify",
                "cwd": cwd,
                "toolName": "read_file",
                "toolInput": {"filePath": "~/.secrets/lane-verify-probe"},
            },
            True,
            "secret-bearing",
        ),
    ]


# `muse plugins validate` runs the muse found on PATH.  That muse is a launcher that finds its install dir from its own
# path, not from HOME, and unless auto-update is off it stamps that dir and starts a background self-update (curl to
# its download host) on a run more than an hour after the last check; MUSE_LAUNCHER_INSTALL=1 installs before
# anything else; XDG_CONFIG_HOME and a credential-path variable decide where its config, lock file and sign-in file
# are.  So validate gets the caller's environment minus every XDG_ and MUSE_ variable, then HOME, the XDG dirs,
# TMPDIR and the credential path inside a throwaway dir, auto-update off and sign-in off.  The one MUSE_ variable
# kept is the plugin feature switch, which is not a path.  (Read from launcher version 3, October 2026, and seen in a
# run of a sandboxed copy; what the Muse binary itself writes during validate is UNVERIFIED.)
_MUSE_VALIDATE_DIRS = (
    ("HOME", ""),
    ("XDG_CONFIG_HOME", "config"),
    ("XDG_DATA_HOME", "data"),
    ("XDG_CACHE_HOME", "cache"),
    ("XDG_STATE_HOME", "state"),
    ("XDG_RUNTIME_DIR", "runtime"),
    ("TMPDIR", "tmp"),
)
_MUSE_VALIDATE_FILES = (("MUSE_AUTH_PATH", ("config", "muse", "auth.json")),)
_MUSE_VALIDATE_SET = (("MUSE_NO_AUTO_UPDATE", "1"), ("MUSE_LOGIN", "0"))
_MUSE_VALIDATE_KEEP = (MUSE_EXPERIMENTAL_ENV,)


def muse_validate_env(scratch: str, base: Mapping[str, str] | None = None) -> dict:
    """The environment `verify` runs `muse plugins validate` with (see _MUSE_VALIDATE_DIRS).  Creates the dirs."""
    base = os.environ if base is None else base
    env = {
        k: v
        for k, v in base.items()
        if not (k.startswith("XDG_") or k.startswith("MUSE_")) or k in _MUSE_VALIDATE_KEEP
    }
    for name, rel in _MUSE_VALIDATE_DIRS:
        path = os.path.join(scratch, rel) if rel else scratch
        os.makedirs(path, mode=0o700, exist_ok=True)
        env[name] = path
    for name, parts in _MUSE_VALIDATE_FILES:
        env[name] = os.path.join(scratch, *parts)
    env.update(_MUSE_VALIDATE_SET)
    return env


def _check_text(target: str, name: str, path: str, expected: str, executable: bool) -> Check:
    have = _read_regular(path)
    if have is None:
        return Check(
            target, name, "FAIL", f"{path} is missing or not a regular file; run `apply tools`"
        )
    if executable and not (os.stat(path).st_mode & 0o111 and os.access(path, os.X_OK)):
        return Check(
            target,
            name,
            "FAIL",
            f"{path} is not executable (mode {os.stat(path).st_mode & 0o777:o})",
        )
    if have != expected.encode("utf-8"):
        return Check(
            target,
            name,
            "FAIL",
            f"{path} differs from what this install_tools writes; re-run `apply tools`",
        )
    return Check(target, name, "PASS", f"{path} current" + (", executable" if executable else ""))


def verify_muse(
    paths: Paths, *, timeout: float = PROBE_TIMEOUT_S, minimal_path: bool = True
) -> list[Check]:
    """Prove the Muse plugin bundle works, without Muse.  The hook command is taken back out of the installed
    manifest and run the way Muse runs a hook: directly (no shell), with an EMPTY environment, from `/`, with
    absolute paths only.  (`minimal_path=False`, the CLI's --no-minimal-path, gives it the caller's PATH instead,
    for a machine where python3 is not where an empty environment looks.)  A known deny payload must print the
    deny shape, an allow payload and a payload for a tool that is not a shell tool must print nothing, and all
    must exit 0.  When `muse` is on PATH, `muse plugins validate` also runs and its answer is reported; an absent
    muse is a SKIP, never a failure.  That runs the real muse, so it is confined (muse_validate_env): HOME, the XDG
    dirs, TMPDIR and Muse's credential path inside a throwaway directory (muse creates a lock file under its config
    dir even to validate, observed), none of the caller's XDG_ or MUSE_ variables except the plugin switch, and
    MUSE_NO_AUTO_UPDATE=1 and MUSE_LOGIN=0, so the launcher neither stamps its install dir nor updates itself.  It
    is confined, not proven read-only: the launcher still runs from its own install dir.  What this cannot see is
    whether the owner has installed and approved the plugin in Muse."""
    t = "muse"
    out: list[Check] = []
    facts = read_guard_facts(paths.stable)
    out.append(
        _check_text(
            t, "plugin.json", paths.muse_manifest, render_muse_manifest(paths.stable), False
        )
    )
    out.append(
        _check_text(
            t,
            "hooks/lane-guard.sh",
            paths.muse_wrapper,
            render_muse_wrapper(paths.stable, facts),
            True,
        )
    )
    out.append(
        _check_shim(
            t,
            FLEET_HOOK_NAME,
            paths.fleet_shim,
            _shim_renderings(functools.partial(render_fleet_hook_shim, facts), paths.fleet_shim),
        )
    )
    out.append(_check_text(t, "shim muse-seat", paths.muse_seat, render_muse_seat(), True))
    argv: list | None = None
    try:
        doc = json.loads((_read_regular(paths.muse_manifest) or b"").decode("utf-8"))
        hooks = doc["capabilities"]["hooks"]
        pre = [h for h in hooks if isinstance(h, dict) and h.get("event") == "PreToolUse"]
        if len(pre) != 1:
            out.append(
                Check(
                    t,
                    "hook command",
                    "FAIL",
                    f"the manifest has {len(pre)} PreToolUse hooks, expected exactly 1",
                )
            )
        else:
            argv = pre[0].get("command")
            extra = sorted(set(pre[0]) & {"matcher"})
            if extra:
                out.append(
                    Check(
                        t,
                        "hook command",
                        "FAIL",
                        "the manifest hook has a matcher, which Muse rejects",
                    )
                )
                argv = None
            elif argv != muse_hook_argv(paths.stable):
                out.append(
                    Check(
                        t,
                        "hook command",
                        "FAIL",
                        f"manifest command {argv!r} is not {muse_hook_argv(paths.stable)!r}",
                    )
                )
                argv = None
            else:
                out.append(Check(t, "hook command", "PASS", " ".join(shlex.quote(a) for a in argv)))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        out.append(
            Check(
                t,
                "hook command",
                "FAIL",
                f"cannot read the hook command from {paths.muse_manifest}: {exc}",
            )
        )
    hook_env: dict = {} if minimal_path else {"PATH": os.environ.get("PATH", "")}
    if argv is None:
        out.append(
            Check(t, "hook-env probes", "FAIL", "not run: no usable hook command in the manifest")
        )
    else:
        for name, payload, must_deny, marker in _muse_cases(
            _probe_integration_dir(paths.registry)
        ):
            res = run_argv(argv, json.dumps(payload).encode("utf-8"), hook_env, timeout, cwd="/")
            problem: str | None = None
            if res.error:
                problem = res.error
            elif res.timed_out:
                problem = f"timed out after {timeout:g}s"
            elif res.returncode != 0:
                problem = f"exit {res.returncode}, expected 0"
            elif must_deny:
                problem = check_deny_output("muse", res.stdout, marker)
            elif res.stdout:
                problem = "produced output, expected none"
            observed = f"exit={res.returncode} stdout={_brief(res.stdout)}"
            if res.stderr:
                observed += f" stderr={_brief(res.stderr, 200)}"
            out.append(
                Check(
                    t,
                    name,
                    "FAIL" if problem else "PASS",
                    (f"{problem}; " if problem else "") + observed,
                )
            )
    muse_bin = shutil.which("muse")
    if not os.path.isdir(paths.muse_bundle):
        out.append(
            Check(
                t, "muse validate", "SKIP", f"there is no bundle at {paths.muse_bundle} to validate"
            )
        )
    elif not muse_bin:
        out.append(
            Check(
                t,
                "muse validate",
                "SKIP",
                "muse is not on PATH, so `muse plugins validate` was not run",
            )
        )
    else:
        with tempfile.TemporaryDirectory(prefix="lane-muse-validate-") as scratch_home:
            res = run_argv(
                [muse_bin, "plugins", "validate", paths.muse_bundle, "--json"],
                b"",
                muse_validate_env(scratch_home),
                max(timeout, 30.0),
            )
        verdict: object = None
        try:
            verdict = json.loads(res.stdout.decode("utf-8")).get("valid")
        except (ValueError, AttributeError):
            pass
        if res.timed_out or res.error:
            out.append(
                Check(
                    t,
                    "muse validate",
                    "WARN",
                    res.error
                    or f"timed out after {max(timeout, 30.0):g}s; the bundle was not validated",
                )
            )
        elif verdict is True and res.returncode == 0:
            out.append(Check(t, "muse validate", "PASS", f"{muse_bin} accepts {paths.muse_bundle}"))
        elif verdict is False or res.returncode not in (0, None):
            out.append(
                Check(
                    t,
                    "muse validate",
                    "FAIL",
                    f"{muse_bin} rejects the bundle (exit {res.returncode}): "
                    f"{_brief(res.stdout or res.stderr, 300)}",
                )
            )
        else:
            out.append(
                Check(
                    t,
                    "muse validate",
                    "WARN",
                    f"could not read a verdict from `muse plugins validate` (exit {res.returncode})",
                )
            )
    out.append(
        Check(
            t,
            "owner actions",
            "SKIP",
            "whether the owner has run `muse plugins install ... --scope user` and `muse plugins approve "
            f"{MUSE_PLUGIN_ID}` is not visible from here (this tool does not read Muse's config)",
        )
    )
    return out


# --------------------------------------------------------------------------- Clutch and Kimi: a marked block in a file we do not own


def block_path(plat: Platform, paths: Paths) -> str:
    if plat.key == "clutch":
        return paths.clutch_patch
    return paths.kimi_config


def block_command(plat: Platform, paths: Paths) -> str:
    """The hook command string the block (or, for Clutch, the stable hooks.json) holds."""
    return fleet_hook_command(paths, plat.fmt)


def block_body(plat: Platform, paths: Paths) -> list[str]:
    """The lines between the markers."""
    if plat.key == "clutch":
        return [
            "- insert:",
            "    - id: fleet-hooks-guards",
            "      name: '@deepseek-ai/dsh-hooks-claude-code'",
            "      config:",
            f"        configPath: {json.dumps(paths.clutch_hooks)}",
        ]
    return [
        "[[hooks]]",
        'event = "PreToolUse"',
        'matcher = "Bash"',
        f"command = {json.dumps(block_command(plat, paths))}",
        f"timeout = {HOOK_TIMEOUT_S}",
    ]


def kimi_fields(plat: Platform, paths: Paths) -> dict:
    """The four fields of the Kimi `[[hooks]]` entry this tool writes, as values (what a parse of the file gives)."""
    return {
        "event": "PreToolUse",
        "matcher": "Bash",
        "command": block_command(plat, paths),
        "timeout": HOOK_TIMEOUT_S,
    }


def block_fields(plat: Platform, paths: Paths) -> dict:
    """The `[[hooks]]` fields this tool writes for the TOML block platform (Kimi)."""
    return kimi_fields(plat, paths)


_TOML_TABLE_RE = re.compile(r"^[ \t]*\[")

# A top-level TOML key, as the structural check sees it:  a bare name, a quoted name or
# a single-quoted name, then an equals sign.  It is the line shape a well-formed
# top-level key/value pair has.
_TOML_KEY_RE = re.compile(
    r"^[ \t]*(?:[A-Za-z0-9_-]+|\"[^\"\n]*\"|'[^'\n]*')"
    r"(?:[ \t]*\.[ \t]*(?:[A-Za-z0-9_-]+|\"[^\"\n]*\"|'[^'\n]*'))*[ \t]*="
)


def _toml_scan(line: str, depth: int, quote: str | None) -> tuple[int, str | None]:
    """The bracket depth and the open string delimiter after reading `line`, both carried across lines.  A value may
    span lines, so `depth` and `quote` are the whole state of a TOML value: inside them the lines are the value's
    text and not keys or tables of their own."""
    i = 0
    while i < len(line):
        ch = line[i]
        if quote is not None:
            if ch == "\\" and quote == '"':
                i += 2  # an escaped character, whatever it is
                continue
            if line.startswith(quote, i):
                i += len(quote)
                quote = None
                continue
            i += 1
            continue
        if line.startswith('"""', i) or line.startswith("'''", i):
            quote = line[i : i + 3]
            i += 3
        elif ch == "#":
            break  # a comment runs to the end of the line
        elif ch == '"' or ch == "'":
            quote = ch
            i += 1
        elif ch in "[{":
            depth += 1
            i += 1
        elif ch in "]}":
            depth -= 1
            i += 1
        else:
            i += 1
    return depth, quote


def _toml_value_end(lines: list[str], start: int) -> int:
    """The index just past the value that begins on `lines[start]`: a multi-line array, inline table or
    triple-quoted string ends on the line that closes it, not on the line its key is on."""
    depth = 0
    quote: str | None = None
    for i in range(start, len(lines)):
        depth, quote = _toml_scan(lines[i], depth, quote)
        if quote is None and depth <= 0:
            return i + 1
    return len(lines)




@dataclass
class BlockPlan:
    key: str
    path: str
    state: str  # ok, skip or refuse
    reason: str = ""
    action: str = "none"  # create, append, replace or none
    new_text: str | None = None
    raw: bytes | None = None
    mode: int | None = None
    exists: bool = False
    command: str = ""
    body: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _toml_structure_problem(text: str) -> str | None:
    """Why `text` is not well-formed TOML, as far as a scanner can tell, or None.

    There is no ``tomllib`` on the minimum Python,  so this is the check that stands in
    for it.  A scanner cannot check every rule of TOML,  but it catches the corruption a
    writer like this one can do:  a value or a string that is never closed,  and a line
    left over from a value that was replaced.

    It reuses ``_toml_scan``,  which already carries the bracket depth and the open
    string across lines,  so a line inside a value is that value's text and not a key.
    """
    depth = 0
    quote: str | None = None
    for lineno, line in enumerate(text.splitlines(), 1):
        at_top = quote is None and depth <= 0
        depth, quote = _toml_scan(line, depth, quote)
        if not at_top:
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _TOML_TABLE_RE.match(line):
            continue
        if not _TOML_KEY_RE.match(line):
            return "config.toml line %d is neither a table header nor a key" % lineno
    if quote is not None:
        return "config.toml has a string that is never closed"
    if depth != 0:
        return "config.toml has a bracket or a brace that is not closed"
    return None


def _has_top_level_key(text: str, name: str) -> bool:
    """True when `name` is a key at the top level of `text`, not inside a table.

    A key under a table belongs to that table,  and a regex over the whole file cannot
    tell the two apart:  a table-scoped `hooks` key is perfectly valid,  and refusing it
    would refuse a good file.  A table header therefore ENDS the top level,  and every
    key after one belongs to that table until the next header.
    """
    depth = 0
    quote: str | None = None
    in_table = False
    pattern = re.compile(r"^[ \t]*%s[ \t]*=" % re.escape(name))
    for line in text.splitlines():
        at_top = quote is None and depth <= 0
        depth, quote = _toml_scan(line, depth, quote)
        if at_top and _TOML_TABLE_RE.match(line):
            # A table header ends the top level:  the keys under it are that table's.
            in_table = True
            continue
        if at_top and pattern.match(line) and not in_table:
            return True
    return False


def _toml_problem(text: str) -> str | None:
    """Why `text` would not load as Kimi's config.toml, or None.  With tomllib (Python 3.11+) the new file has to
    parse; without it the structure is scanned,  which catches a value that was replaced
    and left a line behind,  and a value or a string that is never closed.  The one
    thing checked either way is that no top-level `hooks` key exists beside our array
    of tables."""
    try:
        import tomllib
    except ImportError:
        problem = _toml_structure_problem(text)
        if problem:
            return problem
    else:
        try:
            tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            return f"the new config.toml would not parse as TOML ({exc})"
    # The one thing checked either way:  a top-level `hooks` key would be redefined by
    # the [[hooks]] table this tool writes.
    if _has_top_level_key(text, "hooks"):
        return "config.toml has a top-level `hooks =` key, which a [[hooks]] table would redefine"
    return None


def plan_block(plat: Platform, paths: Paths) -> BlockPlan:
    """Read-only: what `apply` would do to the file that holds this platform's block."""
    path = block_path(plat, paths)
    bp = BlockPlan(
        plat.key, path, "ok", command=block_command(plat, paths), body=block_body(plat, paths)
    )
    if not os.path.isdir(os.path.join(paths.home, *plat.platform_dir.split("/"))):
        bp.state, bp.reason = (
            "skip",
            f"~/{plat.platform_dir} does not exist (platform not installed)",
        )
        return bp
    text: str | None = None
    if os.path.islink(path):
        bp.state, bp.reason = "refuse", f"{path} is a symlink; not writing through it"
        return bp
    if os.path.lexists(path):
        try:
            st = os.stat(path)
            if not stat.S_ISREG(st.st_mode):
                bp.state, bp.reason = "refuse", f"{path} is not a regular file"
                return bp
            bp.raw = _read_bytes(path)
            bp.mode, bp.exists = stat.S_IMODE(st.st_mode), True
            text = bp.raw.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            bp.state, bp.reason = "refuse", f"{path} cannot be read as UTF-8 text ({exc})"
            return bp
        if bp.mode is not None and not bp.mode & 0o200:
            bp.state, bp.reason = (
                "refuse",
                f"{path} is read-only (mode {bp.mode:04o}); not overriding the owner's choice",
            )
            return bp
    try:
        if plat.key == "clutch":
            if text is not None and text.strip() and not CP.is_list_patch(text):
                bp.state, bp.reason = (
                    "refuse",
                    f"{path} is not a top-level YAML list, so it is not a cordis patch; left alone",
                )
                return bp
            new, bp.action = CP.upsert(text, BLOCK_NAME, BLOCK_TOOL, bp.body)
        else:
            # Kimi rewrites its config.toml without comments, so the entry is found by what it says, not by markers
            new, bp.action, extra = TH.plan(
                text, BLOCK_NAME, BLOCK_TOOL, bp.body, block_fields(plat, paths), is_ours
            )
            bp.notes.extend(extra)
    except MB.BlockError as exc:
        bp.state, bp.reason = "refuse", f"{path}: {exc}"
        return bp
    bp.new_text = new
    if plat.key == "kimi":
        problem = _toml_problem(new)
        if problem:
            bp.state, bp.reason = "refuse", problem
    if bp.state == "ok" and bp.exists and not os.access(os.path.dirname(path), os.W_OK | os.X_OK):
        bp.state, bp.reason = "refuse", f"the directory {os.path.dirname(path)} is not writable"
    return bp


def find_kimi(home: str) -> str | None:
    """The `kimi` binary: the one on PATH, else the one Kimi Code installs under its own home (a clean shell or a
    launchd job has no ~/.local/bin on PATH, and ~/.local/bin/kimi is only a link to this file).  The home under
    test, never the real $KIMI_CODE_HOME."""
    found = shutil.which("kimi")
    if found:
        return found
    cand = os.path.join(home, ".kimi-code", "bin", "kimi")
    return cand if os.path.isfile(cand) and os.access(cand, os.X_OK) else None


def _kimi_doctor(text: str, timeout: float, home: str) -> tuple[str, str]:
    """(PASS | FAIL | WARN | SKIP, detail): `kimi doctor` on a scratch copy of config.toml, in a scratch home, with
    auto-install off, so the real config and the real binary are never touched."""
    kimi = find_kimi(home)
    if not kimi:
        return (
            "SKIP",
            "kimi was not found (not on PATH, not at ~/.kimi-code/bin/kimi), so `kimi doctor` was not run",
        )
    with tempfile.TemporaryDirectory(prefix="fleet-kimi-doctor-") as scratch:
        kh = os.path.join(scratch, "kh")
        os.makedirs(kh, mode=0o700)
        os.makedirs(os.path.join(scratch, "home"))
        with open(os.path.join(kh, "config.toml"), "w", encoding="utf-8") as fh:
            fh.write(text)
        with open(os.path.join(kh, "tui.toml"), "w", encoding="utf-8") as fh:
            fh.write("[upgrade]\nauto_install = false\n")
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.path.join(scratch, "home"),
            "KIMI_CODE_HOME": kh,
            "NO_COLOR": "1",
        }
        res = run_argv([kimi, "doctor"], b"", env, max(timeout, 60.0))
    if res.error or res.timed_out:
        return (
            "WARN",
            res.error
            or f"`kimi doctor` timed out after {max(timeout, 60.0):g}s; the file was not validated",
        )
    out = res.stdout.decode("utf-8", "replace")
    if res.returncode == 0 and "All checked config files are valid" in out:
        return "PASS", f"{kimi} doctor accepts the config.toml"
    return (
        "FAIL",
        f"{kimi} doctor rejects the config.toml (exit {res.returncode}): {_brief(res.stdout or res.stderr, 300)}",
    )


def _clutch_dsh(
    new_text: str, paths: Paths, dsh_bin: str | None, timeout: float
) -> tuple[str, str]:
    """(PASS | FAIL | SKIP, detail): the pinned engine's --dump-config on a scratch copy of the profiles."""
    binary = dsh_bin or DC.find_dsh(paths.home, paths.apps_dir)
    if not binary:
        looked = " or ".join(DC.dsh_candidates(paths.home, paths.apps_dir))
        return "SKIP", f"the pinned dsh was not found at {looked} (pass --dsh PATH)"
    ok, detail = DC.check_patch(
        binary,
        new_text,
        os.path.join(paths.home, ".clutch", "dsh", "profiles"),
        ("@deepseek-ai/dsh-hooks-claude-code",),
        timeout=max(timeout, DC.DEFAULT_TIMEOUT),
    )
    return ("PASS" if ok else "FAIL"), detail


def apply_block(
    plat: Platform,
    paths: Paths,
    *,
    now: Callable[[], float] = time.time,
    timeout: float = PROBE_TIMEOUT_S,
    minimal_path: bool = True,
    dsh_bin: str | None = None,
    check_dsh: bool = True,
    check_kimi: bool = True,
) -> Result:
    """Write this platform's marked block.  The fleet shim is probed right now (deny, allow and a `ps`), the new text
    is validated by the tool's own checker, a backup comes first, and the write is atomic."""
    bp = plan_block(plat, paths)
    if bp.state == "skip":
        return Result(plat.key, "skipped", bp.reason)
    if bp.state == "refuse":
        return Result(plat.key, "refused", bp.reason)
    if not (os.path.isfile(paths.fleet_shim) and os.access(paths.fleet_shim, os.X_OK)):
        return Result(
            plat.key,
            "refused",
            f"the fleet hook shim {paths.fleet_shim} is missing or not executable; "
            "run `apply tools` first",
        )
    if plat.key == "clutch":
        want = render_clutch_hooks(paths.stable).encode("utf-8")
        if _read_regular(paths.clutch_hooks) != want:
            return Result(
                plat.key,
                "refused",
                f"{paths.clutch_hooks} is missing or not current; run `apply tools` first",
            )
    checks = probe_command(
        bp.command,
        target=plat.key,
        fmt=plat.fmt,
        shape=plat.shape,
        home=paths.home,
        timeout=timeout,
        minimal_path=minimal_path,
        secret=True,
    )
    bad = [c for c in checks if c.status == "FAIL"]
    if bad:
        return Result(
            plat.key,
            "refused",
            "the installed fleet hook shim fails its probes, so it will not be wired in: "
            + bad[0].detail,
        )
    if bp.action == "none":
        return Result(
            plat.key,
            "unchanged",
            f"{bp.path} already has the "
            + ("entry" if bp.notes else "block")
            + "".join("; " + n for n in bp.notes),
        )
    assert bp.new_text is not None
    notes: list[str] = []
    if plat.key == "clutch":
        if check_dsh:
            status, detail = _clutch_dsh(bp.new_text, paths, dsh_bin, timeout)
            if status == "FAIL":
                return Result(
                    plat.key, "refused", f"the Clutch check does not accept the new patch: {detail}"
                )
            if status == "SKIP":
                return Result(
                    plat.key,
                    "refused",
                    f"{detail}; or pass --no-dsh-check to write the patch unproven",
                )
            notes.append(detail)
        else:
            notes.append("the patch was NOT checked with the engine (--no-dsh-check)")
    else:
        if check_kimi:
            status, detail = _kimi_doctor(bp.new_text, timeout, paths.home)
            if status == "FAIL":
                return Result(plat.key, "refused", detail)
            if status == "SKIP":
                return Result(
                    plat.key,
                    "refused",
                    f"{detail}; or pass --no-kimi-check to write the entry unproven",
                )
            notes.append(detail)
        else:
            notes.append("config.toml was NOT checked with `kimi doctor` (--no-kimi-check)")
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now()))
    backup: str | None = None
    try:
        os.makedirs(os.path.dirname(bp.path), exist_ok=True)
        if bp.exists:
            assert bp.raw is not None
            backup = _make_backup(bp.path, bp.raw, bp.mode, stamp)
        if not _reread_matches(bp.path, bp.raw or b"", bp.exists):
            if backup:
                os.unlink(backup)
            return Result(
                plat.key,
                "failed",
                f"{bp.path} changed while it was being edited; nothing written, retry",
            )
        atomic_write(
            bp.path, bp.new_text.encode("utf-8"), bp.mode if bp.mode is not None else 0o600
        )
    except OSError as exc:
        return Result(
            plat.key, "failed", f"{bp.path} not changed: {type(exc).__name__}: {exc}", backup
        )
    again = plan_block(plat, paths)
    if again.state != "ok" or again.action != "none":
        try:
            if bp.exists and bp.raw is not None:
                atomic_write(bp.path, bp.raw, bp.mode if bp.mode is not None else 0o600)
            else:
                os.unlink(bp.path)
        except OSError:
            pass
        return Result(
            plat.key,
            "failed",
            f"{bp.path} failed validation after the write; the original was restored",
            backup,
        )
    detail = bp.path + (f" (backup {backup})" if backup else " (new file)")
    notes = bp.notes + notes
    if notes:
        detail += "; " + "; ".join(notes)
    return Result(
        plat.key, "added" if bp.action in ("create", "append") else "updated", detail, backup
    )


def _block_command_from_file(plat: Platform, paths: Paths, text: str) -> tuple[str | None, str]:
    """(the hook command string, a problem).  Kimi: the `command = "..."` line inside our block.  Clutch: the command
    in the stable hooks.json."""
    if plat.key == "clutch":
        try:
            doc = json.loads(_read_bytes(paths.clutch_hooks).decode("utf-8"))
            cmd = doc["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            return None, f"cannot read the hook command from {paths.clutch_hooks}: {exc}"
        return (
            (cmd, "")
            if isinstance(cmd, str)
            else (None, f"{paths.clutch_hooks} has no command string")
        )
    try:
        info = TH.inspect(text, BLOCK_NAME, block_fields(plat, paths), is_ours)
    except MB.BlockError as exc:
        return None, str(exc)
    if not info.ours:
        return None, "no [[hooks]] entry of ours has a command line"
    cmd = info.ours[0].command
    return (cmd, "") if cmd else (None, "the fleet [[hooks]] entry has no readable command string")


def verify_block(
    plat: Platform,
    paths: Paths,
    *,
    timeout: float = PROBE_TIMEOUT_S,
    minimal_path: bool = True,
    dsh_bin: str | None = None,
) -> list[Check]:
    """Take the command back out of what is on disk and run it, as for every platform; then ask the tool's own checker
    (the pinned dsh for Clutch, `kimi doctor` for Kimi) about the file as it is now."""
    t = plat.key
    if not os.path.isdir(os.path.join(paths.home, *plat.platform_dir.split("/"))):
        return [
            Check(
                t,
                "platform",
                "SKIP",
                f"~/{plat.platform_dir} does not exist (platform not installed)",
            )
        ]
    path = block_path(plat, paths)
    try:
        text = _read_bytes(path).decode("utf-8")
    except FileNotFoundError:
        return [
            Check(
                t,
                "block",
                "SKIP",
                f"not wired: {path} does not exist, so there is no `{BLOCK_NAME}` block; run `apply {t}`",
            )
        ]
    except (OSError, UnicodeDecodeError) as exc:
        return [
            Check(
                t,
                "block",
                "FAIL",
                f"{path} cannot be read ({exc}); no `{BLOCK_NAME}` block installed",
            )
        ]
    info: TH.Inspection | None = None
    try:
        if plat.key == "kimi":
            # Kimi rewrites config.toml without comments, so the markers can be gone while the hook is still wired:
            # the entry is found by what it says (see toml_hooks)
            info = TH.inspect(text, BLOCK_NAME, block_fields(plat, paths), is_ours)
            body = MB.block_body(text, BLOCK_NAME) if info.state == "block" else None
            not_wired = info.state == "none"
        else:
            body = MB.block_body(text, BLOCK_NAME)
            not_wired = body is None
    except MB.BlockError as exc:
        return [Check(t, "block", "FAIL", f"{path}: {exc}")]
    if not_wired:
        # Opt-in, like muse: the tool is installed but nobody ran `apply {t}`, which is not a broken install.  A bare
        # verify reads it as a skip; naming the platform turns that lone SKIP into a FAIL (see _verify_targets).
        return [
            Check(
                t, "block", "SKIP", f"not wired: no `{BLOCK_NAME}` block in {path}; run `apply {t}`"
            )
        ]
    out: list[Check] = []
    if info is not None and info.state == "stripped":
        if info.current:
            out.append(
                Check(
                    t,
                    "block",
                    "WARN",
                    f"{path} holds the current fleet [[hooks]] entry, but its `{BLOCK_NAME}` "
                    "markers are gone (Kimi Code rewrites config.toml without comments); "
                    "the hook is still wired",
                )
            )
        else:
            out.append(
                Check(
                    t,
                    "block",
                    "FAIL",
                    f"the fleet [[hooks]] entr{'y' if len(info.ours) == 1 else 'ies'} in {path} "
                    f"({len(info.ours)}) is not what this install_tools writes; re-run `apply {t}`",
                )
            )
    elif tuple(body or ()) != tuple(block_body(plat, paths)):
        out.append(
            Check(
                t,
                "block",
                "FAIL",
                f"the block in {path} is not what this install_tools writes; re-run `apply {t}`",
            )
        )
    else:
        out.append(Check(t, "block", "PASS", f"{path} holds the current `{BLOCK_NAME}` block"))
    if info is not None and info.state == "block" and info.outside:
        out.append(
            Check(
                t,
                "duplicate",
                "WARN",
                f"{len(info.outside)} more fleet [[hooks]] entr"
                f"{'y' if len(info.outside) == 1 else 'ies'} outside the block in {path}; "
                f"re-run `apply {t}` to remove them",
            )
        )
    if info is not None and info.other_refs:
        out.append(
            Check(
                t,
                "duplicate",
                "WARN",
                f"{path} names the fleet hook again on line "
                + ", ".join(str(n) for n in info.other_refs)
                + " outside any [[hooks]] entry",
            )
        )
    if plat.key == "clutch":
        want = render_clutch_hooks(paths.stable).encode("utf-8")
        have = _read_regular(paths.clutch_hooks)
        out.append(
            Check(
                t,
                "hooks.json",
                "PASS" if have == want else "FAIL",
                f"{paths.clutch_hooks} "
                + (
                    "is current"
                    if have == want
                    else "is missing or not what this install_tools writes; re-run `apply tools`"
                ),
            )
        )
    cmd, problem = _block_command_from_file(plat, paths, text)
    if cmd is None:
        out.append(Check(t, "hook command", "FAIL", problem))
    else:
        out.append(Check(t, "hook command", "PASS", cmd))
        out.extend(
            probe_command(
                cmd,
                target=t,
                fmt=plat.fmt,
                shape=plat.shape,
                home=paths.home,
                timeout=timeout,
                minimal_path=minimal_path,
                secret=True,
            )
        )
    if plat.key == "clutch":
        status, detail = _clutch_dsh(text, paths, dsh_bin, timeout)
        out.append(Check(t, "dsh --dump-config", status if status != "SKIP" else "SKIP", detail))
        out.append(
            Check(
                t,
                "patch reload",
                "SKIP",
                DC.reload_note(os.path.join(paths.home, ".clutch", "dsh", "profiles"))
                + "; whether the running engine has loaded the plugin is not visible from here",
            )
        )
    else:
        problem = _toml_problem(text)
        out.append(
            Check(
                t,
                "config.toml",
                "FAIL" if problem else "PASS",
                problem or "parses (or no tomllib to ask)",
            )
        )
        status, detail = _kimi_doctor(text, timeout, paths.home)
        out.append(Check(t, "kimi doctor", status, detail))
        out.append(
            Check(
                t,
                "fires",
                "SKIP",
                "whether Kimi Code fires the hook is not visible from here; ask a new "
                "session to run `ps` and expect a refusal",
            )
        )
    return out


# --------------------------------------------------------------------------- MiniMax Code: a plugin bundle in ~/.minimax/plugins


def render_minimax_manifest() -> str:
    """.claude-plugin/plugin.json.  MiniMax needs at least a name; the other two keys are the Claude plugin manifest's."""
    doc = {
        "name": MINIMAX_PLUGIN_ID,
        "version": "2.0.0",
        "description": "MiniMax shell and file guards (written by fleet_lanes.install_tools)",
    }
    return json.dumps(doc, indent=2) + "\n"


def minimax_hook_command(paths: Paths) -> str:
    """MM-owned adapter, compatible deny shape, absolute stable path, and the seat in the command.

    MiniMax gives a hook subprocess a small allowlist of environment variables and no seat variable is
    among them, so the seat travels in the command itself, the way it does for Z Code: MiniMax runs a
    plugin hook command through /bin/sh, and that shell reads the prefix.  The prefix never overrides a
    session's own seat: a launcher's assignment, then an ambient AGENT_SEAT, then the chat tag, and only
    a session that declares none of them takes the platform's own seat.
    """
    command = shlex.quote(os.path.join(paths.stable, MINIMAX_HOOK_NAME))
    return f"{seat_prefix(PLATFORMS['minimax'].seat)} {command}"


def _login_users() -> list[pwd.struct_passwd]:
    """Accounts that own a real home:  root, the regular uid range, and any account with a login shell."""
    try:
        users = pwd.getpwall()
    except OSError:
        return []

    def login_shell(shell: str) -> bool:
        base = os.path.basename((shell or "").strip()).lower()
        return bool(base) and base not in ("false", "nologin", "sync", "shutdown", "halt")

    return [
        u for u in users if u.pw_uid == 0 or 500 <= u.pw_uid < 65534 or login_shell(u.pw_shell)
    ]


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _mode_allows(st: os.stat_result, uid: int, gids: set[int], bit: int) -> bool:
    """Whether the mode bits give `uid` (with `gids`) the permission `bit` (4 read, 2 write, 1 execute)."""
    if st.st_uid == uid:
        return bool(st.st_mode & (bit << 6))
    if st.st_gid in gids:
        return bool(st.st_mode & (bit << 3))
    return bool(st.st_mode & bit)


def _runnable_by(path: str, uid: int, gids: set[int]) -> str | None:
    """None when `uid` can run `path` by its mode bits (search on every directory on the way, execute on the
    file), else why not.  This is the check for a user other than the one running the installer, where
    os.access would answer for the wrong user:  root can run what the target user cannot."""
    real = os.path.realpath(path)
    parts = real.split(os.sep)[1:]
    current = os.sep
    for part in parts[:-1]:
        current = os.path.join(current, part)
        try:
            st = os.stat(current)
        except OSError as exc:
            return f"{current} cannot be checked: {type(exc).__name__}"
        if uid != 0 and not _mode_allows(st, uid, gids, 1):
            return f"{current} does not let uid {uid} reach {path}"
    try:
        st = os.stat(real)
    except OSError as exc:
        return f"{real} cannot be checked: {type(exc).__name__}"
    if not stat.S_ISREG(st.st_mode):
        return f"{real} is not a regular file"
    if uid == 0:
        return None if st.st_mode & 0o111 else f"{real} has no execute bit"
    if not _mode_allows(st, uid, gids, 1):
        return f"{real} is not executable by uid {uid}"
    # The hook is a script:  the kernel reads it to find the interpreter, so execute alone is not enough.
    if not _mode_allows(st, uid, gids, 4):
        return f"{real} is not readable by uid {uid}"
    return None


# The `env` options that take an operand, so the operand is not read as the
# executable:  `env -u NAME /hooks/hook` runs the hook, and NAME is not it.
_ENV_OPTIONS_WITH_OPERAND = ("-u", "--unset", "-C", "--chdir")


def _past_env_prefix(rest: list[str]) -> list[str]:
    """The tokens after an `env` prefix, so the executable behind it can be read.

    An assignment (`NAME=VALUE`) is dropped, an option is dropped, and an option
    that takes an operand is dropped with its operand.  The grammar is in
    `fleet_lanes.install_tools` (`hook_command_executable`);  the two packages ship
    as separate copies, so it is repeated here rather than imported, the way
    `checks_instructions` repeats the marker grammar.
    """
    while rest:
        head = rest[0]
        if head == "--":
            return rest[1:]
        if "=" in head and not head.startswith("-"):
            rest = rest[1:]
            continue
        if head in ("-S", "--split-string"):
            if len(rest) < 2:
                return []
            try:
                rest = shlex.split(rest[1]) + rest[2:]
            except ValueError:
                return []
            continue
        if head in _ENV_OPTIONS_WITH_OPERAND:
            rest = rest[2:]
            continue
        if head.startswith("-"):
            rest = rest[1:]
            continue
        break
    return rest


def hook_command_executable(command: str) -> str:
    """The executable a hook command runs, past an `env NAME=VALUE` prefix.

    A platform whose runtime cannot hand the seat to the hook process writes the seat into the
    command itself (install_tools.seat_prefix), so the first word of such a command is `env` and
    not the hook.  Returns an empty string when the command names no executable.
    """
    try:
        argv = shlex.split(command)
    except ValueError:
        return ""
    if argv and os.path.basename(argv[0]) == "env":
        argv = _past_env_prefix(argv[1:])
    return argv[0] if argv else ""


def hook_home_problem(executable: str, home: str) -> str | None:
    """None when the user who owns `home` can run the hook at `executable`, else why not.

    A runtime runs its hook as the user whose home holds the config.  An installer run as another
    user (root installing for a seat account, say) can write a hook path from its own home, such as
    /root/apps/lane-tools/..., which its own probes run without trouble while the seat's runtime gets
    Permission denied, and MiniMax Code lets every tool call through when its hook cannot run.  So
    the path must not sit in another account's home, and the home's owner must be able to run it.
    """
    # Each path is compared both as written and resolved, so a home reached through a symlink gets the
    # same verdict as the same home spelled out.
    homes = {os.path.abspath(home), os.path.realpath(home)}
    candidates = {os.path.abspath(executable), os.path.realpath(executable)}

    def in_target_home(path: str) -> bool:
        return any(_within(path, h) for h in homes)

    for user in _login_users():
        if not user.pw_dir:
            continue
        others = {os.path.abspath(user.pw_dir), os.path.realpath(user.pw_dir)} - {os.sep}
        if not others or others & homes:
            continue
        # An account whose home holds the target home covers only the paths inside the target home.
        holds_target = any(_within(h, o) for h in homes for o in others)
        for candidate in candidates:
            if holds_target and in_target_home(candidate):
                continue
            inside = next((o for o in others if _within(candidate, o)), None)
            if inside:
                return (
                    f"the hook {executable} is inside {user.pw_name}'s home {inside}, not {home}; "
                    f"run the installer as the user who owns {home}"
                )
    try:
        owner = os.stat(home).st_uid
    except OSError as exc:
        return f"{home} cannot be checked: {type(exc).__name__}"
    if owner == os.geteuid():
        if os.path.isfile(executable) and os.access(executable, os.R_OK | os.X_OK):
            return None
        return (
            f"the hook {executable} is missing, unreadable or not executable by the owner of {home}; "
            "run `apply tools` first"
        )
    try:
        entry = pwd.getpwuid(owner)
        gids = {entry.pw_gid} | {g.gr_gid for g in grp.getgrall() if entry.pw_name in g.gr_mem}
    except (KeyError, OSError):
        gids = set()
    problem = _runnable_by(executable, owner, gids)
    if problem:
        return f"the owner of {home} cannot run the hook: {problem}"
    return None


def render_minimax_hooks(paths: Paths) -> str:
    """hooks/hooks.json.  Only `type: command` exists; `timeout` is whole seconds, 1 to 10."""
    doc = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash|Read|Write|Edit|bash|read|write|edit",
                    "hooks": [
                        {
                            "type": "command",
                            "command": minimax_hook_command(paths),
                            "timeout": MINIMAX_HOOK_TIMEOUT_S,
                        }
                    ],
                }
            ]
        }
    }
    return json.dumps(doc, indent=2) + "\n"


def minimax_expected(paths: Paths) -> dict[str, str]:
    """Relative path (under the bundle) to text."""
    return {
        MINIMAX_MANIFEST_FILE: render_minimax_manifest(),
        MINIMAX_HOOKS_FILE: render_minimax_hooks(paths),
    }


def registry_tree(registry: str) -> str:
    """The first registered ~/Code folder name.  Probes follow the registry, not a literal.

    The registry is required input to a security probe, so an unreadable, unparseable, or
    misshapen one is refused by name instead of degrading to no tree: silently returning ""
    would drop the integration-tree deny probes and let the probe pass without ever running them.
    """
    try:
        payload = json.loads(_read_bytes(registry).decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(
            f"required integration registry is unavailable or invalid: {registry}"
        ) from exc
    if not isinstance(payload, dict):
        raise Refused(f"required integration registry {registry}: top level must be an object")
    apps = payload.get("apps")
    if not isinstance(apps, list):
        raise Refused(f"required integration registry {registry}: 'apps' must be a list")
    for app in apps:
        if not isinstance(app, dict):
            raise Refused(f"required integration registry {registry}: app entries must be objects")
        for candidate in (app.get("codeDir"), app.get("repo")):
            if candidate is None:
                continue
            if not isinstance(candidate, str):
                raise Refused(
                    f"required integration registry {registry}: app paths must be strings"
                )
            # Only the folder name under ~/Code identifies the tree: a registry value
            # spelled as a path or `owner/name` would otherwise probe outside ~/Code.
            name = os.path.basename(candidate.strip().rstrip("/"))
            if name and name not in (".", ".."):
                return name
    raise Refused(f"required integration registry {registry} contains no registered tree")


def probe_minimax_files(
    command: str,
    home: str,
    registry: str,
    timeout: float,
    minimal_path: bool,
    source_registry: str | None = None,
    volume: str = "",
) -> list[Check]:
    """Run MM's compatible file payloads in its restricted subprocess environment.

    `source_registry` names the registry the operator has to repair when `registry` is a staged
    copy that is deleted with the stage; it is reported with the refusal.

    `volume` is the volume the hook shim being probed carries as its default, so the probe writes into the
    code root the guard watches (see _guard_code_root).
    """
    env = {k: os.environ[k] for k in _MINIMAX_HOOK_ENV_KEYS if k in os.environ and k != "HOME"}
    env.update(HOME=home, PATH=MINIMAL_PATH if minimal_path else os.environ.get("PATH", ""))
    try:
        tree = registry_tree(registry)
    except Refused as exc:
        # An unreadable/invalid registry is a failed check, not an abort: letting
        # Refused escape here unwinds through apply_minimax and skips the
        # remaining platforms in `apply all`.
        detail = str(exc)
        if source_registry and source_registry != registry:
            # The staged copy is removed with the stage, so its path is not actionable:
            # name the registry the operator must repair.
            detail = f"{detail}; source registry: {source_registry}"
        return [Check("minimax", "registry-tree", "FAIL", detail)]
    integration = os.path.join(_guard_code_root(home, volume), tree, "probe-placeholder")
    out = []
    for tool, path, deny in (
        ("Read", ".secrets/probe-placeholder", True),
        ("Read", ".env", True),
        ("Write", integration, True),
        ("Edit", ".secrets/probe-placeholder", True),
        ("Read", "public-placeholder", False),
        ("Write", "public-placeholder", False),
        ("read", ".secrets/probe-placeholder", True),
        ("write", integration, True),
        ("edit", ".secrets/probe-placeholder", True),
    ):
        field = "path" if tool in ("read", "write") else "file_path"
        payload = {"tool_name": tool, "tool_input": {field: os.path.join(home, path)}, "cwd": home}
        res = run_shell(command, json.dumps(payload).encode("utf-8"), env, timeout)
        problem = res.error or ("timed out" if res.timed_out else None)
        if not problem and res.returncode != 0:
            problem = f"exit {res.returncode}, expected 0"
        if not problem:
            problem = (
                check_deny_output("claude", res.stdout, "MiniMax")
                if deny
                else ("unexpected output" if res.stdout.strip() or res.stderr.strip() else None)
            )
        missing_sources = [
            source.decode("ascii")
            for source in (b"SECRET_FILE_PATTERNS", b"FLEET_APPS_JSON")
            if source in res.stdout
        ]
        if not problem and missing_sources:
            problem = "required file policy is unavailable or invalid: " + ", ".join(missing_sources)
        out.append(
            Check(
                "minimax",
                f"{tool}/{os.path.basename(path)}/{'deny' if deny else 'allow'}/hook-env",
                "FAIL" if problem else "PASS",
                problem or f"compatible file payload checked ({path})",
            )
        )
    return out


@dataclass
class MinimaxPlan:
    bundle: str
    state: str  # new, stale, current, skip, refuse
    reason: str
    command: str
    files: list[FileStatus]
    manifest_text: str
    hooks_text: str
    notes: list[str]


def _minimax_foreign(bundle: str) -> str | None:
    """None when `bundle` is a directory this tool could have written (only our two files, no symlink, a manifest that
    names our plugin when there is one), else why it is not."""
    if os.path.islink(bundle):
        return f"{bundle} is a symlink; MiniMax Code skips a symlinked plugin and this tool will not write through one"
    if not os.path.isdir(bundle):
        return f"{bundle} exists and is not a directory"
    allowed_files = {MINIMAX_MANIFEST_FILE, MINIMAX_HOOKS_FILE}
    allowed_dirs = {rel.split("/")[0] for rel in allowed_files}
    for dirpath, dirnames, filenames in os.walk(bundle):
        here = os.path.relpath(dirpath, bundle)
        for d in dirnames:
            rel = d if here == "." else here + "/" + d
            if os.path.islink(os.path.join(dirpath, d)):
                return f"{bundle} holds a symlink ({rel}); it is not a directory this tool wrote"
            if rel not in allowed_dirs:
                return f"{bundle} holds {rel}/, which this tool never writes"
        for f in filenames:
            rel = f if here == "." else here + "/" + f
            full = os.path.join(dirpath, f)
            if f == ".DS_Store" and not os.path.islink(full):
                continue  # Finder litter, as in the stable-copy scan; the swap removes it with the old directory
            if rel not in allowed_files or os.path.islink(full):
                return f"{bundle} holds {rel}, which this tool never writes"
    # The manifest is the ownership marker: an empty directory, or one without it, is somebody else's.
    manifest = _read_regular(os.path.join(bundle, *MINIMAX_MANIFEST_FILE.split("/")))
    if manifest is None:
        return (
            f"{bundle}/{MINIMAX_MANIFEST_FILE} is missing or not a regular file, "
            "so this tool cannot tell the directory is its own"
        )
    try:
        doc = json.loads(manifest.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return f"{bundle}/{MINIMAX_MANIFEST_FILE} is not JSON"
    if not isinstance(doc, dict) or doc.get("name") != MINIMAX_PLUGIN_ID:
        return f"{bundle}/{MINIMAX_MANIFEST_FILE} does not name the plugin {MINIMAX_PLUGIN_ID!r}"
    return None


def plan_minimax(paths: Paths, *, follow_symlinks: bool = False) -> MinimaxPlan:
    """Read-only: what `apply minimax` writes into ~/.minimax/plugins/fleet-guard, compared with what is there."""
    bundle = paths.minimax_bundle
    want = minimax_expected(paths)
    cmd = minimax_hook_command(paths)
    files = [FileStatus(rel, "new") for rel in want]

    def plan(state: str, reason: str = "", notes: Sequence[str] = ()) -> MinimaxPlan:
        return MinimaxPlan(
            bundle,
            state,
            reason,
            cmd,
            files,
            want[MINIMAX_MANIFEST_FILE],
            want[MINIMAX_HOOKS_FILE],
            list(notes),
        )

    if not os.path.isdir(os.path.join(paths.home, MINIMAX_PLUGIN_REL.split("/")[0])):
        return plan("skip", "~/.minimax does not exist (platform not installed)")
    refusal, outside, link = _link_check(bundle, paths.home, MINIMAX_PLUGIN_REL, follow_symlinks)
    if refusal:
        return plan("refuse", refusal)
    notes = [link] if link else []
    if os.path.lexists(bundle):
        foreign = _minimax_foreign(bundle)
        if foreign:
            return plan("refuse", foreign)
        files = []
        for rel, text in want.items():
            have = _read_regular(os.path.join(bundle, *rel.split("/")))
            files.append(
                FileStatus(
                    rel,
                    "same"
                    if have == text.encode("utf-8")
                    else ("new" if have is None else "changed"),
                )
            )
        state = "current" if all(f.status == "same" for f in files) else "stale"
    else:
        state = "new"
    if state != "current" and outside:
        return plan("refuse", outside, notes)
    return plan(state, "", notes)


def apply_minimax(
    paths: Paths,
    *,
    timeout: float = PROBE_TIMEOUT_S,
    minimal_path: bool = True,
    shim_proven: bool = False,
    follow_symlinks: bool = False,
) -> Result:
    """Write the plugin directory through the shared atomic install path.

    A first install uses one rename. An update exchanges a probed stage with the live
    plugin, retaining the old tree in an owner-only backup container outside plugins/.
    """
    mp = plan_minimax(paths, follow_symlinks=follow_symlinks)
    if mp.state == "skip":
        return Result("minimax", "skipped", mp.reason)
    if mp.state == "refuse":
        return Result("minimax", "refused", mp.reason)
    # MiniMax lets every tool call through when its hook cannot run, so a hook path the home's owner cannot
    # execute is no guard at all, however well it passes probes run as the installer's own user.
    home_problem = hook_home_problem(os.path.join(paths.stable, MINIMAX_HOOK_NAME), paths.home)
    if home_problem:
        return Result("minimax", "refused", home_problem)
    if not shim_proven:
        if not (
            os.path.isfile(os.path.join(paths.stable, MINIMAX_HOOK_NAME))
            and os.access(os.path.join(paths.stable, MINIMAX_HOOK_NAME), os.X_OK)
        ):
            return Result(
                "minimax",
                "refused",
                f"the MiniMax hook {minimax_hook_command(paths)} is missing or not executable; run `apply tools` first",
            )
        bad = [
            c
            for c in probe_command(
                mp.command,
                target="minimax",
                fmt="claude",
                shape="claude",
                home=paths.home,
                timeout=timeout,
                minimal_path=minimal_path,
                secret=True,
            )
            if c.status == "FAIL"
        ]
        bad.extend(
            c
            for c in probe_minimax_files(
                mp.command,
                paths.home,
                paths.registry,
                timeout,
                minimal_path,
                volume=_baked_volume(os.path.join(paths.stable, MINIMAX_HOOK_NAME)),
            )
            if c.status == "FAIL"
        )
        if bad:
            return Result(
                "minimax",
                "refused",
                "the installed fleet hook fails its probes, so it will not be wired in: "
                + bad[0].detail,
            )
    if mp.state == "current":
        return Result("minimax", "unchanged", f"{mp.bundle} already holds the plugin")
    want = minimax_expected(paths)
    stage: str | None = None
    backup_root: str | None = None
    created_backup_root = False
    swap_prepared = False
    try:
        os.makedirs(os.path.dirname(mp.bundle), exist_ok=True)
        # Stage beside the REAL plugins/ directory: when plugins/ is a symlink to another filesystem, a stage under
        # ~/.minimax would make the final rename fail with EXDEV.
        plugins_real = os.path.realpath(os.path.dirname(mp.bundle))
        stage_parent = os.path.dirname(plugins_real)
        if mp.state == "stale":
            backup_root = os.path.join(stage_parent, ".fleet-guard-backups")
            created_backup_root = not os.path.lexists(backup_root)
            _backup_container(backup_root)
        stage = tempfile.mkdtemp(
            prefix="backup-" if backup_root else ".fleet-guard-stage-",
            dir=backup_root or stage_parent,
        )
        _write_tree(stage, {rel: text.encode("utf-8") for rel, text in want.items()})
        staged_inode = _path_inode(stage)
        old_inode = _path_inode(mp.bundle)
        if staged_inode is None or staged_inode == (-1, -1) or old_inode == (-1, -1):
            raise Refused("cannot identify stage and active plugin before swap")
        swap_prepared = True
        outcome = _swap_dir(stage, mp.bundle)
        if not outcome.installed:
            if outcome.cleanup_stage:
                shutil.rmtree(stage, ignore_errors=True)
            if created_backup_root and backup_root:
                try:
                    os.rmdir(backup_root)
                except OSError:
                    pass
            return Result("minimax", "failed", outcome.problem, outcome.backup)
        if outcome.problem:
            return Result(
                "minimax", "failed",
                outcome.problem + (f"; old backup {outcome.backup}" if outcome.backup else ""),
                outcome.backup,
            )
        stage = None
    except Refused as exc:
        if stage:
            shutil.rmtree(stage, ignore_errors=True)
        if created_backup_root and backup_root:
            try:
                os.rmdir(backup_root)
            except OSError:
                pass
        return Result("minimax", "refused", str(exc))
    except BaseException as exc:
        state, cleanup_stage, backup = (
            _failed_swap_state(stage, mp.bundle, staged_inode, old_inode)
            if stage and swap_prepared else ("swap not attempted", True, None)
        )
        if stage and cleanup_stage:
            shutil.rmtree(stage, ignore_errors=True)
            if created_backup_root and backup_root:
                try:
                    os.rmdir(backup_root)
                except OSError:
                    pass
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        return Result(
            "minimax", "failed",
            f"{mp.bundle} swap error; {state}; stage path {stage}: {type(exc).__name__}: {exc}",
            backup,
        )
    for rel, text in want.items():
        if _read_regular(os.path.join(mp.bundle, *rel.split("/"))) != text.encode(
            "utf-8"
        ) or os.path.islink(mp.bundle):
            return Result(
                "minimax",
                "failed",
                f"live=new; {mp.bundle}/{rel} is not what was written; "
                "check it and re-run `apply minimax`"
                + (f"; old backup {outcome.backup}" if outcome.backup else ""),
                outcome.backup,
            )
    return Result(
        "minimax",
        "added" if mp.state == "new" else "updated",
        f"{mp.bundle} (a real directory: {MINIMAX_MANIFEST_FILE}, {MINIMAX_HOOKS_FILE})"
        + (f"; old backup {outcome.backup}" if outcome.backup else ""),
        outcome.backup,
    )


# What MiniMax gives a hook process: a small allowlist, and nothing of the caller's shell (so no AGENT_SEAT and no kill switch).
_MINIMAX_HOOK_ENV_KEYS = ("HOME", "LANG", "TERM", "SHELL", "USER", "TMPDIR")


def _minimax_hook_from_file(path: str, paths: Paths) -> tuple[str | None, list[Check]]:
    """(the hook command, checks) read back out of the written hooks.json, with every shape rule MiniMax applies."""
    t = "minimax"
    raw = _read_regular(path)
    if raw is None:
        return None, [
            Check(
                t,
                "hooks.json",
                "FAIL",
                f"{path} is missing or not a regular file; run `apply minimax`",
            )
        ]
    try:
        doc = json.loads(raw.decode("utf-8"))
        groups = doc["hooks"]["PreToolUse"]
        if not isinstance(groups, list) or len(groups) != 1:
            raise ValueError(
                f"expected exactly 1 PreToolUse group, found {len(groups) if isinstance(groups, list) else type(groups).__name__}"
            )
        group = groups[0]
        if group.get("matcher") != "Bash|Read|Write|Edit|bash|read|write|edit":
            raise ValueError(
                f"matcher is {group.get('matcher')!r}, expected 'Bash|Read|Write|Edit|bash|read|write|edit'"
            )
        hooks = group.get("hooks")
        if not isinstance(hooks, list) or len(hooks) != 1:
            raise ValueError("expected exactly 1 hook in the group")
        hook = hooks[0]
        if hook.get("type") != "command":
            raise ValueError(f"hook type is {hook.get('type')!r}; MiniMax only runs 'command'")
        timeout = hook.get("timeout")
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 10:
            raise ValueError(f"timeout is {timeout!r}; MiniMax wants whole seconds, 1 to 10")
        cmd = hook.get("command")
        if not isinstance(cmd, str) or not is_ours(cmd):
            raise ValueError("the hook command is not the fleet hook")
    except (ValueError, KeyError, TypeError, AttributeError, UnicodeDecodeError) as exc:
        return None, [Check(t, "hooks.json", "FAIL", f"{path}: {exc}")]
    out = [
        Check(
            t,
            "hooks.json",
            "PASS",
            f"PreToolUse, matcher Bash|Read|Write|Edit|bash|read|write|edit, type command, timeout {timeout}s",
        )
    ]
    if raw != render_minimax_hooks(paths).encode("utf-8"):
        out.append(
            Check(
                t,
                "hooks.json current",
                "FAIL",
                f"{path} differs from what this install_tools writes; re-run `apply minimax`",
            )
        )
        return None, out
    return cmd, out


def verify_minimax(
    paths: Paths, *, timeout: float = PROBE_TIMEOUT_S, minimal_path: bool = True
) -> list[Check]:
    """Prove the plugin denies, without MiniMax.  The bundle must be a REAL directory (MiniMax skips symlinks) whose plugin.json
    has a name; the hook command is taken back out of the written hooks.json and run the way a shell runs it, with a lane
    deny, a secret deny and an allow, and once more in the small environment MiniMax gives a hook.  What this cannot see
    is whether MiniMax Code fires the hook."""
    t = "minimax"
    if not os.path.isdir(os.path.join(paths.home, ".minimax")):
        return [Check(t, "platform", "SKIP", "~/.minimax does not exist (platform not installed)")]
    bundle = paths.minimax_bundle
    if not os.path.lexists(bundle):
        return [
            Check(t, "bundle", "SKIP", f"not wired: {bundle} does not exist; run `apply minimax`")
        ]
    if os.path.islink(bundle) or not os.path.isdir(bundle):
        return [
            Check(
                t,
                "bundle",
                "FAIL",
                f"{bundle} is not a real directory (MiniMax Code skips a symlinked plugin); "
                "move it aside and run `apply minimax`",
            )
        ]
    out: list[Check] = [Check(t, "bundle", "PASS", f"{bundle} is a real directory")]
    raw = _read_regular(paths.minimax_manifest)
    if raw is None:
        out.append(
            Check(
                t,
                "plugin.json",
                "FAIL",
                f"{paths.minimax_manifest} is missing or not a regular file; run `apply minimax`",
            )
        )
    else:
        try:
            doc = json.loads(raw.decode("utf-8"))
            name = doc.get("name") if isinstance(doc, dict) else None
        except (ValueError, UnicodeDecodeError):
            name = None
        if not isinstance(name, str) or not name:
            out.append(
                Check(
                    t,
                    "plugin.json",
                    "FAIL",
                    f"{paths.minimax_manifest} has no `name`; MiniMax cannot load the plugin",
                )
            )
        elif raw != render_minimax_manifest().encode("utf-8"):
            out.append(
                Check(
                    t,
                    "plugin.json",
                    "FAIL",
                    f"{paths.minimax_manifest} differs from what this install_tools writes; re-run `apply minimax`",
                )
            )
        else:
            out.append(Check(t, "plugin.json", "PASS", f"name={name!r}"))
    out.append(
        _check_shim(
            t,
            MINIMAX_HOOK_NAME,
            os.path.join(paths.stable, MINIMAX_HOOK_NAME),
            _shim_renderings(render_minimax_hook_shim, os.path.join(paths.stable, MINIMAX_HOOK_NAME)),
        )
    )
    cmd, got = _minimax_hook_from_file(paths.minimax_hooks, paths)
    out.extend(got)
    if cmd is None:
        out.append(
            Check(t, "hook-env probes", "FAIL", "not run: no usable hook command in hooks.json")
        )
        return out
    out.append(Check(t, "hook command", "PASS", cmd))
    executable = hook_command_executable(cmd)
    home_problem = (
        hook_home_problem(executable, paths.home)
        if executable
        else f"{cmd!r} is not a parseable command"
    )
    out.append(
        Check(
            t,
            "hook runnable by home owner",
            "FAIL" if home_problem else "PASS",
            home_problem or f"the owner of {paths.home} can run {executable}",
        )
    )
    out.extend(
        probe_command(
            cmd,
            target=t,
            fmt="claude",
            shape="claude",
            home=paths.home,
            timeout=timeout,
            minimal_path=minimal_path,
            secret=True,
        )
    )
    env = {k: os.environ[k] for k in _MINIMAX_HOOK_ENV_KEYS if k in os.environ and k != "HOME"}
    env["HOME"] = paths.home
    env["PATH"] = MINIMAL_PATH if minimal_path else os.environ.get("PATH", "")
    for name, command, marker in (
        ("deny/hook-env", DENY_COMMAND, DENY_MARKER),
        ("secret/hook-env", SECRET_DENY_COMMAND, SECRET_DENY_MARKER),
    ):
        res = run_shell(
            cmd,
            json.dumps(probe_payload("claude", command, paths.home)).encode("utf-8"),
            env,
            timeout,
        )
        if res.error:
            problem: str | None = res.error
        elif res.timed_out:
            problem = f"timed out after {timeout:g}s"
        elif res.returncode != 0:
            problem = f"exit {res.returncode}, expected 0"
        else:
            problem = check_deny_output("claude", res.stdout, marker)
        out.append(
            Check(
                t,
                name,
                "FAIL" if problem else "PASS",
                (f"{problem}; " if problem else "")
                + f"exit={res.returncode} stdout={_brief(res.stdout)}",
            )
        )
    # The verify CLI surfaces an invalid registry as a structured refusal
    # (main prints `REFUSED ...`), not a downgraded check FAIL: verify runs a
    # single platform, so the `apply all` unwind the downgrade inside
    # probe_minimax_files protects against does not apply here.
    registry_tree(paths.registry)
    out.extend(
        probe_minimax_files(
            cmd,
            paths.home,
            paths.registry,
            timeout,
            minimal_path,
            volume=_baked_volume(os.path.join(paths.stable, MINIMAX_HOOK_NAME)),
        )
    )
    switch, _off = guard_switch()
    if _is_off(os.environ.get(switch, "")):
        out.append(
            Check(
                t,
                "guard-switch-env",
                "WARN",
                f"{switch}={os.environ.get(switch)!r} is set in the environment this command runs in: the probes scrub it, "
                "and MiniMax gives a hook no such variable",
            )
        )
    out.append(
        Check(
            t,
            "fires",
            "SKIP",
            "whether MiniMax Code fires the hook is not visible from here; ask a new session to "
            "run a process listing and expect a refusal",
        )
    )
    return out


# --------------------------------------------------------------------------- Copilot CLI: a fleet-owned hooks file


def render_copilot_hooks(paths: Paths) -> str:
    """~/.copilot/hooks/fleet-lane-guard.json.  Version 1, one PreToolUse group with matcher Bash and one command
    hook (timeoutSec 5), running the fleet hook in the Claude contract."""
    doc = {
        "version": 1,
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        {
                            "type": "command",
                            "command": fleet_hook_command(paths, "claude"),
                            "timeoutSec": HOOK_TIMEOUT_S,
                        }
                    ],
                }
            ]
        },
    }
    return json.dumps(doc, indent=2) + "\n"


def copilot_expected(paths: Paths) -> dict:
    return json.loads(render_copilot_hooks(paths))


def _copilot_foreign(doc: object, paths: Paths) -> str | None:
    """Why a file at our own hooks path is not one this tool wrote, or None.  A file that holds any hook that is not
    ours, any other event, or any other top-level key is somebody else's and is left alone."""
    if not isinstance(doc, dict):
        return "it is JSON but not an object"
    if doc == copilot_expected(paths) or doc == {}:
        return None
    if set(doc) - {"version", "hooks"}:
        return (
            "it holds top-level keys this tool never writes ("
            + ", ".join(sorted(set(doc) - {"version", "hooks"}))
            + ")"
        )
    hooks = doc.get("hooks")
    if not isinstance(hooks, dict):
        return "its hooks value is not an object"
    if set(hooks) - {"PreToolUse"}:
        return (
            "it holds hook events this tool never writes ("
            + ", ".join(sorted(set(hooks) - {"PreToolUse"}))
            + ")"
        )
    total = 0
    for group in hooks.get("PreToolUse") or []:
        inner = group.get("hooks") if isinstance(group, dict) else None
        if not isinstance(inner, list):
            return "a PreToolUse group holds no hook list"
        for hook in inner:
            total += 1
            if not isinstance(hook, dict) or not is_ours(hook.get("command")):
                return "it holds a hook this tool did not write"
    if total == 0:
        return "it holds no fleet hook and is not a file this tool wrote"
    return None


@dataclass
class CopilotPlan:
    path: str
    state: str  # new, stale, current, skip, refuse
    reason: str
    command: str
    text: str
    notes: list[str] = field(default_factory=list)
    raw: bytes | None = None
    mode: int | None = None
    exists: bool = False


def plan_copilot(paths: Paths, *, follow_symlinks: bool = False) -> CopilotPlan:
    """Read-only: what `apply copilot` writes into ~/.copilot/hooks/fleet-lane-guard.json."""
    path = paths.copilot_hooks
    cmd = fleet_hook_command(paths, "claude")
    text = render_copilot_hooks(paths)

    def plan(state: str, reason: str = "", notes: Sequence[str] = ()) -> CopilotPlan:
        return CopilotPlan(path, state, reason, cmd, text, list(notes))

    if not os.path.isdir(os.path.join(paths.home, ".copilot")):
        return plan("skip", "~/.copilot does not exist (platform not installed)")
    refusal, outside, link = _link_check(path, paths.home, COPILOT_HOOKS_REL, follow_symlinks)
    if refusal:
        return plan("refuse", refusal)
    notes = [link] if link else []
    if os.path.islink(path):
        return plan(
            "refuse", f"{path} is a symlink; this tool writes a real file there, not through a link"
        )
    if os.path.lexists(path):
        if not os.path.isfile(path):
            return plan("refuse", f"{path} exists and is not a regular file")
        try:
            cfg = load_config(path)
        except Refused as exc:
            return plan("refuse", str(exc))
        foreign = _copilot_foreign(cfg.doc, paths)
        if foreign:
            return plan("refuse", f"{path}: {foreign}; left alone")
        cp = plan("current" if cfg.doc == copilot_expected(paths) else "stale", "", notes)
        cp.raw, cp.mode, cp.exists = cfg.raw, cfg.mode, cfg.exists
        if cp.state != "current" and outside:
            return plan("refuse", outside, notes)
        return cp
    if outside:
        return plan("refuse", outside, notes)
    return plan("new", "", notes)


def apply_copilot(
    paths: Paths,
    *,
    now: Callable[[], float] = time.time,
    timeout: float = PROBE_TIMEOUT_S,
    minimal_path: bool = True,
    shim_proven: bool = False,
    follow_symlinks: bool = False,
) -> Result:
    """Write the fleet-owned Copilot hooks file, with a backup first, but only if the fleet hook denies right now."""
    cp = plan_copilot(paths, follow_symlinks=follow_symlinks)
    if cp.state == "skip":
        return Result("copilot", "skipped", cp.reason)
    if cp.state == "refuse":
        return Result("copilot", "refused", cp.reason)
    if not shim_proven:
        if not (os.path.isfile(paths.fleet_shim) and os.access(paths.fleet_shim, os.X_OK)):
            return Result(
                "copilot",
                "refused",
                f"the fleet hook {paths.fleet_shim} is missing or not executable; run `apply tools` first",
            )
        bad = [
            c
            for c in probe_command(
                cp.command,
                target="copilot",
                fmt="claude",
                shape="claude",
                home=paths.home,
                timeout=timeout,
                minimal_path=minimal_path,
                secret=True,
            )
            if c.status == "FAIL"
        ]
        if bad:
            return Result(
                "copilot",
                "refused",
                "the installed fleet hook fails its probes, so it will not be wired in: "
                + bad[0].detail,
            )
    if cp.state == "current":
        return Result("copilot", "unchanged", f"{cp.path} already holds the hook")
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now()))
    backup: str | None = None
    # The lock covers the re-read,  the write,  the validation and the rollback,  so a
    # second installer cannot write between this check and this write.
    with _target_lock(paths.home, cp.path):
        try:
            _makedirs_private(os.path.dirname(cp.path))
            if cp.exists:
                assert cp.raw is not None
                backup = _make_backup(cp.path, cp.raw, cp.mode, stamp)
            if not _reread_matches(cp.path, cp.raw or b"", cp.exists):
                if backup:
                    os.unlink(backup)
                return Result(
                    "copilot",
                    "failed",
                    f"{cp.path} changed while it was being written; nothing written, retry",
                )
            atomic_write(cp.path, cp.text.encode("utf-8"), cp.mode if cp.mode is not None else 0o644)
        except OSError as exc:
            return Result(
                "copilot", "failed", f"{cp.path} not changed: {type(exc).__name__}: {exc}", backup
            )
        try:
            after = json.loads(_read_bytes(cp.path).decode("utf-8"))
            ok = after == copilot_expected(paths) and bool(locate(after, PLATFORMS["copilot"]))
        except (OSError, ValueError):
            ok = False
        if not ok:
            try:
                if cp.exists and cp.raw is not None:
                    atomic_write(cp.path, cp.raw, cp.mode if cp.mode is not None else 0o644)
                else:
                    os.unlink(cp.path)
            except OSError:
                pass
            return Result(
                "copilot",
                "failed",
                f"{cp.path} failed validation after the write; the original was restored",
                backup,
            )
    detail = cp.path + (f" (backup {backup})" if backup else " (new file)")
    return Result("copilot", "added" if cp.state == "new" else "updated", detail, backup)


def verify_copilot(
    paths: Paths, *, timeout: float = PROBE_TIMEOUT_S, minimal_path: bool = True
) -> list[Check]:
    """Take the command back out of the written hooks file and run it.  What this cannot see is whether Copilot
    fires a preToolUse hook, which is UNVERIFIED on this Mac and stays a SKIP."""
    t = "copilot"
    if not os.path.isdir(os.path.join(paths.home, ".copilot")):
        return [Check(t, "platform", "SKIP", "~/.copilot does not exist (platform not installed)")]
    path = paths.copilot_hooks
    if not os.path.lexists(path):
        return [
            Check(t, "hooks file", "SKIP", f"not wired: {path} does not exist; run `apply copilot`")
        ]
    if os.path.islink(path) or not os.path.isfile(path):
        return [Check(t, "hooks file", "FAIL", f"{path} is not a regular file")]
    out: list[Check] = [Check(t, "hooks file", "PASS", f"{path} is a regular file")]
    facts = read_guard_facts(paths.stable)
    out.append(
        _check_shim(
            t,
            FLEET_HOOK_NAME,
            paths.fleet_shim,
            _shim_renderings(functools.partial(render_fleet_hook_shim, facts), paths.fleet_shim),
        )
    )
    try:
        cfg = load_config(path)
        entries = locate(cfg.doc, PLATFORMS["copilot"])
    except Refused as exc:
        out.append(Check(t, "hooks entry", "FAIL", str(exc)))
        return out
    if cfg.doc != copilot_expected(paths):
        out.append(
            Check(
                t,
                "hooks entry",
                "FAIL",
                f"{path} differs from what this install_tools writes; re-run `apply copilot`",
            )
        )
        return out
    if not entries or entries[0].problems:
        out.append(
            Check(
                t,
                "hooks entry",
                "FAIL",
                f"{path}: "
                + ("; ".join(entries[0].problems) if entries else "no fleet hook under PreToolUse"),
            )
        )
        return out
    out.append(Check(t, "hooks entry", "PASS", f"{entries[0].where} command={entries[0].command}"))
    out.extend(
        probe_command(
            entries[0].command,
            target=t,
            fmt="claude",
            shape="claude",
            home=paths.home,
            timeout=timeout,
            minimal_path=minimal_path,
            secret=True,
        )
    )
    switch, _off = guard_switch()
    if _is_off(os.environ.get(switch, "")):
        out.append(
            Check(
                t,
                "guard-switch-env",
                "WARN",
                f"{switch}={os.environ.get(switch)!r} is set in the environment this command runs in; the probes scrub it",
            )
        )
    out.append(
        Check(
            t,
            "fires",
            "SKIP",
            "whether Copilot CLI fires this PreToolUse hook is UNVERIFIED (no live preToolUse record on this "
            "Mac); the owner proof is a new Copilot session asked to run a process listing, which must be refused",
        )
    )
    return out


# --------------------------------------------------------------------------- OpenCode: a local plugin listed in opencode.json


def opencode_entry(paths: Paths) -> str:
    """The plugin array entry: the stable plugin directory by absolute path."""
    return paths.opencode_plugin_dir


_OPENCODE_PLUGIN_FILES = ("index.ts", "fleet-lane-guard.ts")


def _fleet_opencode_path(entry: str) -> bool:
    """True for the plugin directory, or one of the two files earlier releases listed inside it, under any
    fleet stable directory (`<somewhere>/lane-tools/opencode-plugin`), whichever machine or release wrote it.
    The `lane-tools` parent is what makes it ours:  a plugin that merely sits in a directory called
    `opencode-plugin` belongs to someone else and is left alone."""
    parts = [part for part in entry.replace("\\", "/").split("/") if part not in ("", ".")]
    if len(parts) >= 2 and parts[-1] == "opencode-plugin" and parts[-2] == "lane-tools":
        return True
    return (
        len(parts) >= 3
        and parts[-1] in _OPENCODE_PLUGIN_FILES
        and parts[-2] == "opencode-plugin"
        and parts[-3] == "lane-tools"
    )


def _is_opencode_ours(entry: object, paths: Paths) -> bool:
    """Whether `entry` is this tool's own plugin entry:  this stable directory itself, the file forms earlier
    releases listed inside it (whatever `--stable-dir` named it), and an entry a previous machine or stable
    root recorded under a `lane-tools` directory.  Never a bare suffix test:  a user's plugin that happens to
    sit in a directory called `opencode-plugin` is not ours."""
    ours_here = {opencode_entry(paths)}
    ours_here.update(
        os.path.join(paths.stable, "opencode-plugin", name) for name in _OPENCODE_PLUGIN_FILES
    )

    def ours(value: str) -> bool:
        return value in ours_here or _fleet_opencode_path(value)

    if isinstance(entry, str):
        return ours(entry)
    if isinstance(entry, (list, tuple)) and entry and isinstance(entry[0], str):
        return ours(entry[0])
    return False


def opencode_merge(doc: dict, paths: Paths) -> tuple[dict, str]:
    """(new document, action): the plugins array holds our absolute path exactly once.  Every other key and entry
    is preserved as it is.  A `plugins` or legacy `plugin` value that is not a list (or a string, for the legacy
    key) raises ShapeError.  A config written by the previous release keeps the old `plugin` key:  our entry is
    moved out of it into `plugins` and the key is dropped once it holds nothing, so a stale entry cannot make
    verify pass while OpenCode ignores it."""
    new = copy.deepcopy(doc)
    legacy = new.get("plugin")
    if legacy is not None:
        if isinstance(legacy, str):
            if _is_opencode_ours(legacy, paths):
                new.pop("plugin", None)
        elif isinstance(legacy, list):
            kept = [e for e in legacy if not _is_opencode_ours(e, paths)]
            if kept:
                new["plugin"] = kept
            else:
                new.pop("plugin", None)
        else:
            raise ShapeError("'plugin' in opencode.json is not a list")
    plugins = new.get("plugins")
    if plugins is None:
        plugins = new["plugins"] = []
    if not isinstance(plugins, list):
        raise ShapeError("'plugins' in opencode.json is not a list")
    want = opencode_entry(paths)
    ours = [i for i, e in enumerate(plugins) if _is_opencode_ours(e, paths)]
    if len(ours) == 1 and plugins[ours[0]] == want:
        return new, "unchanged"
    if not ours:
        plugins.append(want)
        return new, "added"
    first = ours[0]
    plugins[first] = want
    for i in reversed(ours[1:]):
        del plugins[i]
    return new, "updated"


@dataclass(frozen=True)
class OpencodeEngine:
    """One OpenCode engine a host runs beside the account's own (a row of OPENCODE_ENGINES)."""

    label: str
    config_dir: str  # the engine's `$XDG_CONFIG_HOME/opencode`, relative to the apps folder
    home: str = ""  # the HOME that engine's hook processes run with, relative to the apps folder; "" when it is no fixed place


# Another OpenCode engine on a host has its own config root, because the unit that starts it gives it its own
# XDG_CONFIG_HOME and HOME, so the account's own opencode.json never reaches it and no plugin loads there.  One row per
# engine.  A row is managed only where its config directory exists, so a host without the engine plans, applies and
# verifies nothing for it, and another engine is one more row here and no new code:  the fleet's rule is one shared tool,
# never a copy per seat.  Both paths are relative to the apps folder the environment names (FLEET_APPS_ROOT), never to a
# literal host path.
OPENCODE_ENGINES: tuple[OpencodeEngine, ...] = (
    OpencodeEngine("BotFleet engine", "cli-state/opencode/config/opencode", "runtime/botfleet-server/home"),
)


@dataclass(frozen=True)
class OpencodeRoot:
    """One OpenCode config root this tool can list the plugin in:  the account's own (`label` empty) or an engine's.

    `anchor` and `rel` say where `opencode.json` may resolve:  a symlinked config is written through inside the anchor
    (the XDG root, or the home for the default) and refused outside it without --follow-symlinks.
    """

    label: str
    directory: str
    home: str  # the HOME that root's hook processes run with, where the guard reads its mode file
    anchor: str
    rel: str
    shared: bool = False  # an engine row whose directory is the account's own in this session:  one file, handled once

    @property
    def config(self) -> str:
        return os.path.join(self.directory, "opencode.json")

    @property
    def tag(self) -> str:
        """How a line of output names the root:  nothing for the account's own, the engine's label for an engine."""
        return f"[{self.label}] " if self.label else ""


def opencode_roots(paths: Paths) -> list[OpencodeRoot]:
    """Every OpenCode config root on this host, the account's own first:  `<XDG root>/opencode` when the environment names
    one (OpenCode's own rule) and `~/.config/opencode` otherwise, then each engine row whose config directory exists under
    the apps folder."""
    own_dir = paths.opencode_config_dir
    if paths.xdg_config_home:
        own = OpencodeRoot("", own_dir, paths.home, paths.xdg_config_home, "opencode/opencode.json")
    else:
        own = OpencodeRoot("", own_dir, paths.home, paths.home, OPENCODE_CONFIG_REL)
    roots = [own]
    seen = {os.path.realpath(own_dir)}
    for engine in OPENCODE_ENGINES:
        directory = os.path.join(paths.apps_dir, *engine.config_dir.split("/"))
        if not os.path.isdir(directory):
            continue
        real = os.path.realpath(directory)
        shared = real in seen
        seen.add(real)
        home = os.path.join(paths.apps_dir, *engine.home.split("/")) if engine.home else ""
        roots.append(OpencodeRoot(engine.label, directory, home, directory, "opencode.json", shared))
    return roots


@dataclass
class OpencodeRootPlan:
    root: OpencodeRoot
    state: str  # new, stale, current, refuse
    reason: str = ""
    notes: list[str] = field(default_factory=list)
    cfg: Loaded | None = None
    new_text: str | None = None


def _plan_opencode_root(
    paths: Paths, root: OpencodeRoot, *, follow_symlinks: bool, stale: bool = False
) -> OpencodeRootPlan:
    """Read-only: what listing the plugin does to one root's opencode.json.  Only the entry is described; no other key of
    the file (which holds credential-shaped values) is ever read into the result.  `stale` true plans a write although
    the merge changes nothing, for a root whose entry names a plugin file that is not what this version writes."""
    config = root.config
    refusal, outside, link = _link_check(config, root.anchor, root.rel, follow_symlinks)
    if refusal:
        return OpencodeRootPlan(root, "refuse", refusal)
    notes = [link] if link else []
    try:
        cfg = load_config(config)
        new_doc, action = opencode_merge(cfg.doc, paths)
    except Refused as exc:
        return OpencodeRootPlan(root, "refuse", str(exc), notes)
    state = {
        "added": "new" if not cfg.exists else "stale",
        "updated": "stale",
        "unchanged": "current",
    }[action]
    if stale and state == "current":
        state = "stale"
    if state != "current":
        if outside:
            return OpencodeRootPlan(root, "refuse", outside, notes)
        if cfg.unparseable_numbers:
            return OpencodeRootPlan(
                root,
                "refuse",
                f"{config} holds numbers JSON cannot represent ({_first(cfg.unparseable_numbers)}); "
                "strict parsers reject the file and a rewrite would change them; fix the file first",
                notes,
            )
        if cfg.duplicate_keys:
            return OpencodeRootPlan(
                root,
                "refuse",
                f"{config} has duplicate key(s) {_first(cfg.duplicate_keys)} in one object; a rewrite would "
                "silently keep only the last value; fix the file first",
                notes,
            )
        if cfg.lossy_numbers:
            return OpencodeRootPlan(
                root,
                "refuse",
                f"{config} holds number(s) a rewrite would change ({_first(cfg.lossy_numbers)}); "
                "refusing to touch it",
                notes,
            )
        if cfg.exists and cfg.mode is not None and not cfg.mode & 0o200:
            return OpencodeRootPlan(
                root,
                "refuse",
                f"{config} is read-only (mode {cfg.mode:04o}); not overriding the owner's choice",
                notes,
            )
    return OpencodeRootPlan(root, state, "", notes, cfg, dump_config(new_doc, cfg))


@dataclass
class OpencodePlan:
    config: str  # the account's own opencode.json
    entry: str
    state: str  # new, stale, current, skip, refuse  (the account's own root)
    reason: str = ""
    notes: list[str] = field(default_factory=list)
    cfg: Loaded | None = None
    new_text: str | None = None
    plugin_text: str = ""
    roots: list[OpencodeRootPlan] = field(
        default_factory=list
    )  # every root `apply opencode` handles:  the account's own, then each engine's
    other: list[OpencodeRoot] = field(
        default_factory=list
    )  # engine rows whose directory is this session's own root already

    @property
    def engines(self) -> list[OpencodeRootPlan]:
        return self.roots[1:]

    @property
    def action(self) -> str:
        """What `apply opencode` does across every root:  the first of refuse, update, add and unchanged that any root
        needs, and skip when there is no root to handle."""
        states = [r.state for r in self.roots] or ["skip"]
        for state, action in (
            ("refuse", "refuse"),
            ("stale", "update"),
            ("new", "add"),
            ("current", "unchanged"),
        ):
            if state in states:
                return action
        return "skip"


def plan_opencode(paths: Paths, *, follow_symlinks: bool = False) -> OpencodePlan:
    """Read-only: what `apply opencode` does to the plugins array of each opencode.json on this host, the account's own
    and every other engine's (OPENCODE_ENGINES).  Only the entry is described; no other key of those files (which hold
    credential-shaped values) is ever read into the output."""
    entry = opencode_entry(paths)
    plugin_text = render_opencode_plugin()
    roots = opencode_roots(paths)
    own = roots[0]
    notes: list[str] = []
    engines: list[OpencodeRootPlan] = []
    other: list[OpencodeRoot] = []
    for engine in roots[1:]:
        if engine.shared:
            other.append(engine)
            notes.append(
                f"[{engine.label}] this session's own config root is that engine's ({engine.config}): "
                "it is planned once, as the account's own"
            )
            continue
        engines.append(_plan_opencode_root(paths, engine, follow_symlinks=follow_symlinks))
    if not os.path.isdir(own.directory):
        return OpencodePlan(
            own.config, entry, "skip", f"{own.directory} does not exist (platform not installed)", notes,
            plugin_text=plugin_text, roots=engines, other=other,
        )
    have_plugin = _read_regular(paths.opencode_plugin)
    if have_plugin is None:
        notes.append(f"{paths.opencode_plugin} is not in the stable dir yet; `apply tools` writes it")
        plugin_current = False
    elif have_plugin != plugin_text.encode("utf-8"):
        notes.append(f"{paths.opencode_plugin} is not what this install_tools writes; `apply tools` refreshes it")
        plugin_current = False
    else:
        plugin_current = True
    mine = _plan_opencode_root(paths, own, follow_symlinks=follow_symlinks, stale=not plugin_current)
    return OpencodePlan(
        own.config, entry, mine.state, mine.reason, list(mine.notes) + notes, mine.cfg, mine.new_text,
        plugin_text, [mine] + engines, other,
    )


def _write_opencode_root(
    paths: Paths, planned: OpencodeRootPlan, now: Callable[[], float]
) -> tuple[str, str, str | None]:
    """List the stable plugin directory by absolute path in one root's opencode.json.  (status, detail, backup):  added,
    updated, refused or failed.  A backup is owner-only (0600) whatever the file's mode, so a file that holds a token never
    gains a second readable copy."""
    cfg = planned.cfg
    config, tag = planned.root.config, planned.root.tag
    assert cfg is not None and planned.new_text is not None
    try:
        reparsed = json.loads(planned.new_text)
        _doc, act = opencode_merge(reparsed, paths)
        if act != "unchanged":
            return "refused", f"{tag}the merged document does not hold the plugin entry", None
    except (ValueError, Refused) as exc:
        return "refused", f"{tag}the merged document is not valid: {exc}", None
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now()))
    backup: str | None = None
    real = cfg.real
    # The lock covers the re-read,  the write,  the validation and the rollback,  so a
    # second installer cannot write between this check and this write.
    with _target_lock(paths.home, real):
        try:
            _makedirs_private(os.path.dirname(real))
            if cfg.exists:
                backup = _make_backup(real, cfg.raw, cfg.mode, stamp)
            if not _reread_matches(real, cfg.raw, cfg.exists):
                if backup:
                    os.unlink(backup)
                return "failed", f"{tag}{config} changed while it was being merged; nothing written, retry", None
            atomic_write(real, planned.new_text.encode("utf-8"), cfg.mode if cfg.mode is not None else 0o600)
        except OSError as exc:
            return "failed", f"{tag}{config} not changed: {type(exc).__name__}: {exc}", backup
        try:
            after = json.loads(_read_bytes(real).decode("utf-8"))
            _doc, act = opencode_merge(after, paths)
            ok = act == "unchanged"
        except (OSError, ValueError, Refused):
            ok = False
        if not ok:
            try:
                if cfg.exists:
                    atomic_write(real, cfg.raw, cfg.mode if cfg.mode is not None else 0o600)
                else:
                    os.unlink(real)
            except OSError:
                pass
            return (
                "failed",
                f"{tag}{config} failed validation after the write; the original was restored",
                backup,
            )
    detail = tag + config + (f" (backup {backup})" if backup else " (new file)")
    return ("added" if not cfg.exists else "updated"), detail, backup


def apply_opencode(
    paths: Paths,
    *,
    now: Callable[[], float] = time.time,
    timeout: float = PROBE_TIMEOUT_S,
    minimal_path: bool = True,
    shim_proven: bool = False,
    follow_symlinks: bool = False,
) -> Result:
    """List the stable plugin directory by absolute path in the plugins array of every opencode.json on this host:  the
    account's own, then each other engine's (OPENCODE_ENGINES).  The plugin and the hook it runs are the same for every
    root, so they are proven once, before the first root is written; the roots are then independent, and the result is
    the worst of them.  A backup is owner-only (0600) whatever the file's mode, so a file that holds a token never gains
    a second readable copy."""
    op = plan_opencode(paths, follow_symlinks=follow_symlinks)
    if not op.roots:
        return Result("opencode", "skipped", op.reason)
    if op.action in ("add", "update"):
        if _read_regular(paths.opencode_plugin) != render_opencode_plugin().encode("utf-8"):
            return Result(
                "opencode",
                "refused",
                f"{paths.opencode_plugin} is missing or not current; run `apply tools` first",
            )
        if not shim_proven:
            if not (os.path.isfile(paths.fleet_shim) and os.access(paths.fleet_shim, os.X_OK)):
                return Result(
                    "opencode",
                    "refused",
                    f"the fleet hook {paths.fleet_shim} is missing or not executable; run `apply tools` first",
                )
            bad = [
                c
                for c in probe_command(
                    fleet_hook_command(paths, "claude"),
                    target="opencode",
                    fmt="claude",
                    shape="claude",
                    home=paths.home,
                    timeout=timeout,
                    minimal_path=minimal_path,
                    secret=True,
                )
                if c.status == "FAIL"
            ]
            if bad:
                return Result(
                    "opencode",
                    "refused",
                    "the installed fleet hook fails its probes, so it will not be wired in: "
                    + bad[0].detail,
                )
    outcomes: list[tuple[str, str, str | None]] = []
    for planned in op.roots:
        tag = planned.root.tag
        if planned.state == "refuse":
            outcomes.append(("refused", tag + planned.reason, None))
        elif planned.state == "current":
            outcomes.append(
                ("unchanged", f"{tag}{planned.root.config} already lists the plugin", None)
            )
        else:
            outcomes.append(_write_opencode_root(paths, planned, now))
    status = next(s for s in ("refused", "failed", "updated", "added", "unchanged") if any(o[0] == s for o in outcomes))
    backup = next((o[2] for o in outcomes if o[2] is not None), None)
    return Result("opencode", status, "; ".join(o[1] for o in outcomes), backup)


_HOOK_BODY_RE = re.compile(
    r'ctx\.tool\.hook\(\s*"execute\.before"\s*,\s*(?:async\s+)?\(\s*\w+\s*\)\s*=>\s*\{(.*?)\n {4}\}\);',
    re.DOTALL,
)
_HOOK_PATH_RE = re.compile(
    r"const\s+(\w+)\s*=\s*join\(\s*dirname\(\s*fileURLToPath\(\s*import\.meta\.url\s*\)\s*\)\s*,\s*"
    r'"\.\."\s*,\s*"fleet-guard-hook"\s*\)\s*;'
)
_TOP_LEVEL_FUNCTION_RE = r"function\s+{name}\s*\([^)]*\)\s*(?::\s[^{{]*)?\{{(.*?)\n\}}"
_AWAITED_CALL_RE = re.compile(r"(\w+)\s*=\s*await\s+(\w+)\s*\(")  # `reason = await runGuard(`:  (the result, the callee)


_AWAITED_CALLEE_RE = re.compile(r"await\s+(\w+)\s*\(")
_SPAWN_RE = re.compile(r"\bspawn\(")


def _function_body(name: str, text: str) -> str:
    """The body of the top-level function `name` in the plugin text, or "" when there is none."""
    match = re.search(_TOP_LEVEL_FUNCTION_RE.format(name=re.escape(name)), text, re.DOTALL)
    return match.group(1) if match else ""


def _spawns_a_child(name: str, text: str) -> bool:
    """Whether the function `name` starts a child process itself, or awaits one function that does (one level down).
    The command guard is the one such function the hook awaits;  a session-move judge that only reads paths is not."""
    body = _function_body(name, text)
    if not body:
        return False
    if _SPAWN_RE.search(body):
        return True
    return any(_SPAWN_RE.search(_function_body(callee, text)) for callee in set(_AWAITED_CALLEE_RE.findall(body)))


def opencode_wiring(plugin_text: str) -> list[tuple[str, bool, str]]:
    """What the plugin TEXT proves, with no session to start (each row is (label, holds, what is missing)):  the
    `execute.before` callback awaits the command guard and throws the reason it returns, and that guard spawns the fleet
    hook, whose path is derived from the plugin's own file, in the Claude format.  Nothing is read by position:  the
    guard is whichever awaited function starts a child process (itself or one call down), its result is whatever
    variable the hook assigns it to, and the hook's path is whatever variable is derived beside the plugin.  So this
    follows a rename, and a hook that also awaits other judges, and fails only when the wiring itself is gone."""
    rows: list[tuple[str, bool, str]] = []
    hook = _HOOK_BODY_RE.search(plugin_text)
    body = hook.group(1) if hook else ""
    callees = list(dict.fromkeys(_AWAITED_CALLEE_RE.findall(body)))
    guard = next((name for name in callees if _spawns_a_child(name, plugin_text)), "")
    thrown = False
    if guard:
        # `reason = ... await runGuard(`:  the result is assigned through whatever condition stands in between.
        assigned = re.search(r"(\w+)\s*=\s*[^;=]{0,160}?await\s+" + re.escape(guard) + r"\s*\(", body)
        thrown = bool(assigned) and bool(re.search(r"throw new Error\(\s*" + re.escape(assigned.group(1)) + r"\s*\)", body))
    calls = bool(guard) and thrown
    rows.append(
        (
            "wiring: hook calls guard",
            calls,
            ""
            if calls
            else "the execute.before callback does not await the command guard and throw the reason it returns",
        )
    )
    path = _HOOK_PATH_RE.search(plugin_text)
    spawned = False
    if guard and path:
        pattern = re.compile(r"spawn\(\s*" + re.escape(path.group(1)) + r'\s*,\s*\[\s*"--format"\s*,\s*"claude"\s*\]')
        spawned = any(
            pattern.search(_function_body(name, plugin_text))
            for name in [guard, *_AWAITED_CALLEE_RE.findall(_function_body(guard, plugin_text))]
        )
    rows.append(
        (
            "wiring: guard runs hook",
            spawned,
            ""
            if spawned
            else "no function the hook awaits spawns the fleet-guard-hook beside the plugin in the Claude format",
        )
    )
    return rows


def _mode_file_rel() -> str:
    """`.config/fleet/lane-guard-mode`, the mode file's place under a home (placement.py owns it)."""
    try:
        from . import placement

        return placement.MODE_FILE_REL
    except Exception:  # noqa: BLE001 - the literal is the same path;  verify must still speak
        return os.path.join(".config", "fleet", "lane-guard-mode")


OPENCODE_LIVE_PROOFS = (
    "A live deny was proven by hand, not by this command: on 2026-10-22 (OpenCode v2.1.1: a temp checkout was refused "
    "and an allowed command ran) and on 2026-12-17 (a live session refused a temp checkout again)"
)


def _engine_entry_checks(paths: Paths, root: OpencodeRoot, plugin_here: bool) -> list[Check]:
    """The plugin entry of one engine's opencode.json, read back the way the account's own is."""
    t, name, tag = "opencode", "engine entry", root.tag
    config = root.config
    if not os.path.exists(os.path.realpath(config)):
        return [
            Check(
                t,
                name,
                "FAIL",
                f"{tag}no opencode.json in {root.directory}, so no fleet-guard hook is listed for that engine; "
                "run `apply tools`, then `apply opencode`",
            )
        ]
    try:
        cfg = load_config(config)
    except Refused as exc:
        return [Check(t, name, "FAIL", f"{tag}{exc}")]
    if cfg.unparseable_numbers:
        return [
            Check(
                t,
                name,
                "FAIL",
                f"{tag}{config} holds numbers JSON cannot represent ({_first(cfg.unparseable_numbers)}); "
                "the platform's JSON parser rejects the whole file, so no plugin loads",
            )
        ]
    plugins = cfg.doc.get("plugins")
    if not isinstance(plugins, list):
        return [
            Check(t, name, "FAIL", f"{tag}{config} has no plugins list; the guard plugin is not listed")
        ]
    ours = [e for e in plugins if _is_opencode_ours(e, paths)]
    want = opencode_entry(paths)
    out: list[Check] = []
    if not ours:
        out.append(
            Check(t, name, "FAIL", f"{tag}no fleet-guard hook entry in {config}; run `apply opencode`")
        )
    elif ours != [want]:
        out.append(
            Check(
                t,
                name,
                "FAIL",
                f"{tag}{config} lists the fleet plugin {len(ours)} times or by a stale path; "
                "re-run `apply opencode`",
            )
        )
    elif not plugin_here:
        out.append(
            Check(
                t,
                name,
                "FAIL",
                f"{tag}{config} lists the fleet plugin, which is not in the stable dir; run `apply tools`",
            )
        )
    else:
        out.append(Check(t, name, "PASS", f"{tag}{config} lists {want} exactly once"))
    for problem in _switch_warnings(cfg.doc):
        out.append(Check(t, "engine hook-switch", "FAIL", f"{tag}{config}: {problem}"))
    return out


def _engine_coverage_check(root: OpencodeRoot) -> Check:
    """What the guard can do inside that engine, said rather than claimed.  The plugin runs fleet-guard-hook with the
    engine's own environment, so the guard reads the mode file under the engine's HOME, not the account's.  Without one
    there, only the rules that are always on apply (a fleet checkout in temp, and a new one under ~/Code);  the classes a
    mode file blocks are not blocked in that engine."""
    t, name, tag = "opencode", "engine coverage", root.tag
    if not root.home:
        return Check(
            t,
            name,
            "SKIP",
            f"{tag}the engine row does not say where that engine's HOME is, so the mode file its guard reads "
            "cannot be looked at from here",
        )
    mode_file = os.path.join(root.home, *_mode_file_rel().split("/"))
    if not os.path.isdir(root.home):
        return Check(
            t,
            name,
            "WARN",
            f"{tag}the engine's HOME ({root.home}) does not exist, so its guard reads no mode file:  only the "
            "rules that are always on apply there",
        )
    if os.path.isfile(mode_file):
        return Check(
            t,
            name,
            "PASS",
            f"{tag}the mode file under that engine's HOME ({mode_file}) is the one its guard reads, so the "
            "classes it blocks are blocked in that engine too",
        )
    return Check(
        t,
        name,
        "WARN",
        f"{tag}no mode file under that engine's HOME ({mode_file}), so its guard applies only the rules that "
        "are always on:  a fleet checkout in temp, and a new one under ~/Code.  The classes a mode file blocks "
        "are not blocked in that engine;  write the file there to widen it",
    )


def verify_opencode(
    paths: Paths, *, timeout: float = PROBE_TIMEOUT_S, minimal_path: bool = True
) -> list[Check]:
    """The plugin entry is read back out of every opencode.json on this host and the plugin file is checked against what
    this tool writes; the guard command the plugin runs is then probed directly.  Whether OpenCode loads the plugin and
    denies a live call is not something this command can see:  it has no session to start, so it states what the text
    proves and what was proven by hand, and stays a SKIP.  Each other engine (OPENCODE_ENGINES) gets its own rows, with
    the coverage it really has there."""
    t = "opencode"
    roots = opencode_roots(paths)
    own, engines = roots[0], roots[1:]
    plugin_here = os.path.isfile(paths.opencode_plugin)
    if not os.path.isdir(own.directory):
        out = [
            Check(
                t, "platform", "SKIP", f"{own.directory} does not exist (platform not installed)"
            )
        ]
    elif not plugin_here:
        out = [
            Check(
                t,
                "plugin file",
                "SKIP",
                f"not wired: {paths.opencode_plugin} does not exist; run `apply tools`",
            )
        ]
    else:
        out = _verify_opencode_own(paths, own, timeout=timeout, minimal_path=minimal_path)
    for root in engines:
        if not root.shared:
            out.extend(_engine_entry_checks(paths, root, plugin_here))
        out.append(_engine_coverage_check(root))
        out.append(
            Check(
                t,
                "engine fires",
                "SKIP",
                f"{root.tag}UNVERIFIED: no session of that engine has been asked for a command the guard must "
                "refuse; the by-hand proofs were on the account's own engine, and verify cannot start a session",
            )
        )
    return out


def _verify_opencode_own(
    paths: Paths, own: OpencodeRoot, *, timeout: float, minimal_path: bool
) -> list[Check]:
    """The account's own config root:  the plugin file, its wiring, the entry, the guard probes and the firing."""
    t = "opencode"
    out: list[Check] = []
    out.append(
        _check_text(t, "plugin file", paths.opencode_plugin, render_opencode_plugin(), False)
    )
    plugin_text = (_read_regular(paths.opencode_plugin) or b"").decode("utf-8", "replace")
    for needle, label in (
        ("Plugin.define", "V2 Plugin.define entry"),
        ('ctx.tool.hook("execute.before"', "V2 execute.before hook"),
        ("throw new Error(reason)", "V2 throw-to-deny"),
        ("fleet-guard-hook", "stable fleet hook"),
    ):
        out.append(
            Check(
                t,
                label,
                "PASS" if needle in plugin_text else "FAIL",
                f"{paths.opencode_plugin} "
                + ("contains it" if needle in plugin_text else f"does not contain {needle}"),
            )
        )
    for label, holds, missing in opencode_wiring(plugin_text):
        out.append(
            Check(
                t,
                label,
                "PASS" if holds else "FAIL",
                f"{paths.opencode_plugin} " + ("is wired that way" if holds else missing),
            )
        )
    if "Authorization" in plugin_text or "Bearer" in plugin_text:
        out.append(
            Check(
                t,
                "no credential copy",
                "FAIL",
                "the plugin text names an authorization value; it must hold none",
            )
        )
    else:
        out.append(Check(t, "no credential copy", "PASS", "the plugin text holds no credential"))
    facts = read_guard_facts(paths.stable)
    out.append(
        _check_shim(
            t,
            FLEET_HOOK_NAME,
            paths.fleet_shim,
            _shim_renderings(functools.partial(render_fleet_hook_shim, facts), paths.fleet_shim),
        )
    )
    config = own.config
    if not os.path.exists(os.path.realpath(config)):
        out.append(Check(t, "config", "FAIL", f"{config} does not exist; no plugin listed"))
        return out
    try:
        cfg = load_config(config)
    except Refused as exc:
        out.append(Check(t, "config", "FAIL", str(exc)))
        return out
    if cfg.unparseable_numbers:
        out.append(
            Check(
                t,
                "config",
                "FAIL",
                f"{config} holds numbers JSON cannot represent ({_first(cfg.unparseable_numbers)}); "
                "the platform's JSON parser rejects the whole file, so no plugin loads",
            )
        )
        return out
    plugins = cfg.doc.get("plugins")
    if not isinstance(plugins, list):
        out.append(
            Check(
                t,
                "plugin entry",
                "FAIL",
                f"{config} has no plugins list; the guard plugin is not listed",
            )
        )
        return out
    ours = [e for e in plugins if _is_opencode_ours(e, paths)]
    want = opencode_entry(paths)
    if ours == [want]:
        out.append(Check(t, "plugin entry", "PASS", f"plugins array lists {want} exactly once"))
    elif not ours:
        out.append(
            Check(
                t,
                "plugin entry",
                "FAIL",
                f"no fleet plugin entry in {config}; run `apply opencode`",
            )
        )
        return out
    else:
        out.append(
            Check(
                t,
                "plugin entry",
                "FAIL",
                f"{config} lists the fleet plugin {len(ours)} times or by a stale path; re-run `apply opencode`",
            )
        )
        return out
    out.extend(
        probe_command(
            fleet_hook_command(paths, "claude"),
            target=t,
            fmt="claude",
            shape="claude",
            home=paths.home,
            timeout=timeout,
            minimal_path=minimal_path,
            secret=True,
        )
    )
    for problem in _switch_warnings(cfg.doc):
        out.append(Check(t, "hook-switch", "FAIL", f"{config}: {problem}"))
    out.append(
        Check(
            t,
            "fires",
            "SKIP",
            "UNVERIFIED by this command: verify has no OpenCode session to start, so it does not load the "
            "plugin and sends no live call; the rows above prove the plugin text, its entry and the guard "
            "command only.  " + OPENCODE_LIVE_PROOFS + ".  The proof for a new host or a new version is a new "
            "session asked for a process listing, which must be refused",
        )
    )
    return out


# --------------------------------------------------------------------------- zcode: the Bash-tool seat default


def _resolve_zcode_tool(tool: str, paths: Paths) -> str | None:
    """The absolute path of the real tool, from the apply-time PATH with the shim dir itself removed, or
    None.  The dir is removed from the search so a re-apply on a host whose shell already has the dir at
    the front of PATH resolves the REAL tool and never the shim (a shim whose exec target is itself would
    recurse forever the first time it ran)."""
    entries = [
        p
        for p in os.environ.get("PATH", "").split(os.pathsep)
        if p and os.path.abspath(p) != os.path.abspath(paths.zcode_seat_bin)
    ]
    found = shutil.which(tool, path=os.pathsep.join(entries))
    if not found:
        return None
    found = os.path.abspath(found)
    if os.path.realpath(found) == os.path.realpath(os.path.join(paths.zcode_seat_bin, tool)):
        return None
    return found


@dataclass
class ZcodeSeatPlan:
    shim_dir: str
    bashrc: str
    state: str  # blocked (a tool is off PATH), current, new (nothing written yet), stale (something differs)
    missing: list[str]  # the tools apply would refuse on
    resolved: dict[str, str]  # tool -> the exec target apply would bake in
    shims: list[FileStatus]  # per tool, versus what apply would write (status pending while blocked)
    dir_state: str  # absent, ok, wrong-mode, foreign (a file or a symlink, or a dir holding junk is a warning)
    bashrc_action: str  # create, prepend, replace, hand, none, refused
    bashrc_reason: str  # the refusal reason when bashrc_action is refused
    hand_line: int | None  # first line of the earlier hand-written seat block, when there is one
    stray: list[str]  # seat lines outside any block we manage, left alone
    warnings: list[str]


def _zcode_bashrc_read(bashrc: str) -> tuple[str, bytes | None, str]:
    """(kind, raw, reason) for ~/.bashrc as the seat default sees it, read-only.  kind is "absent"
    (nothing there), "regular" (raw holds the file's bytes) or "unmanageable" (reason names why apply
    will not touch the file:  a symlink, a directory, a FIFO or another non-regular file, one this
    process cannot read, or one it cannot even examine).  One verdict shared by plan, apply and verify,
    so the three can never disagree about whether the profile is a file install_tools may manage, and
    an unmanageable profile can never reach a write."""
    if os.path.islink(bashrc):
        return ("unmanageable", None, f"{bashrc} is a symlink; refusing to manage it")
    try:
        st = os.lstat(bashrc)
    except FileNotFoundError:
        return ("absent", None, "")
    except OSError:
        return (
            "unmanageable",
            None,
            f"{bashrc} cannot be examined by this process; refusing to manage it",
        )
    if not stat.S_ISREG(st.st_mode):
        return (
            "unmanageable",
            None,
            f"{bashrc} exists and is not a regular file; refusing to manage it",
        )
    try:
        with open(bashrc, "rb") as fh:
            return ("regular", fh.read(), "")
    except OSError:
        return (
            "unmanageable",
            None,
            f"{bashrc} cannot be read by this process; refusing to manage it",
        )


def _zcode_bashrc_classify(text: str) -> tuple[str, int | None, list[str]]:
    """(action, hand_line, stray) for ~/.bashrc's current content, read-only.  The action is what apply
    would do:  replace (our marked block differs from what this version writes; the span is replaced in
    place), hand (the earlier hand-written seat block from before the installer managed the file; apply
    removes it and prepends the marked block), prepend (no block of ours; the block goes at the TOP of
    the file, so it runs before any early interactivity guard or PATH loop the file may hold), or none.
    The hand line is the first line of the hand block when there is one.  Stray lists the seat lines
    OUTSIDE any region we manage (a hand-set AGENT_SEAT export or a PATH reference to the shim dir);
    apply leaves every one of them alone and reports them, because they are the owner's content and the
    shim guard makes a second declaration harmless.  Raises Refused for markers that cannot be trusted:
    one marker of a pair, or more than one pair, means the file was edited mid-surgery and guessing
    would corrupt it.  It also refuses layouts it cannot splice safely:  an end marker ahead of its
    begin marker (splicing at crossed indexes duplicates unrelated lines) and a hand-written block that
    shares any line range with the managed one (a replace would rewrite or orphan the other block's
    lines).  The stray report names the line number and what matched, never the raw line:  a profile
    can carry a credential on the same line as a seat word."""
    lines = text.split("\n")
    begin = f"# --- begin {ZCODE_SEAT_BLOCK_NAME}"
    end = f"# --- end {ZCODE_SEAT_BLOCK_NAME}"
    ours_b = [i for i, ln in enumerate(lines) if ln.startswith(begin)]
    ours_e = [i for i, ln in enumerate(lines) if ln.startswith(end)]
    if len(ours_b) > 1 or len(ours_e) > 1:
        raise Refused(
            f"{len(ours_b)} begin and {len(ours_e)} end markers of the marked {ZCODE_SEAT_BLOCK_NAME} block; "
            "expected one pair; remove the extra blocks by hand, then re-run"
        )
    if bool(ours_b) != bool(ours_e):
        raise Refused(
            f"one marker of the {ZCODE_SEAT_BLOCK_NAME} pair is missing ("
            + (f"begin at line {ours_b[0] + 1}" if ours_b else f"end at line {ours_e[0] + 1}")
            + "); restore or remove the partial block by hand, then re-run"
        )
    if ours_b and ours_e[0] < ours_b[0]:
        raise Refused(
            f"the end marker of the {ZCODE_SEAT_BLOCK_NAME} pair (line {ours_e[0] + 1}) appears before its "
            f"begin marker (line {ours_b[0] + 1}); restore the order or remove the block by hand, then re-run"
        )
    hand_line: int | None = None
    hand_b = [i for i, ln in enumerate(lines) if ln.startswith(ZCODE_SEAT_HAND_BEGIN)]
    hand_e = [i for i, ln in enumerate(lines) if ln.startswith(ZCODE_SEAT_HAND_END)]
    if len(hand_b) > 1 or len(hand_e) > 1 or bool(hand_b) != bool(hand_e):
        raise Refused(
            "the earlier hand-written seat block markers cannot be trusted ("
            + f"{len(hand_b)} begin, {len(hand_e)} end); fix them by hand, then re-run"
        )
    if hand_b and hand_e[0] < hand_b[0]:
        raise Refused(
            f"the end marker of the hand-written seat block (line {hand_e[0] + 1}) appears before its begin "
            f"marker (line {hand_b[0] + 1}); restore the order or remove the block by hand, then re-run"
        )
    # The reversed checks above have already sorted each pair, so the [0] indexes are the mins and the
    # [1]-free form below is a plain interval overlap, containment included.
    if ours_b and hand_b and ours_b[0] <= hand_e[0] and hand_b[0] <= ours_e[0]:
        raise Refused(
            f"the hand-written seat block (lines {hand_b[0] + 1}-{hand_e[0] + 1}) and the marked "
            f"{ZCODE_SEAT_BLOCK_NAME} block (lines {ours_b[0] + 1}-{ours_e[0] + 1}) overlap; the two spans "
            "cannot be rewritten independently; separate or remove one of them by hand, then re-run"
        )
    if hand_b:
        hand_line = hand_b[0] + 1
    managed: set[int] = set()
    if ours_b:
        managed.update(range(ours_b[0], ours_e[0] + 1))
    if hand_b:
        managed.update(range(hand_b[0], hand_e[0] + 1))
    stray = []
    for i, ln in enumerate(lines):
        if i in managed or not ln.strip():
            continue
        matched = [w for w in ("AGENT_SEAT", ZCODE_SEAT_BIN_DIRNAME) if w in ln]
        if matched:
            stray.append(f"line {i + 1}: mentions {' and '.join(matched)} outside any managed block")
    if ours_b:
        block = render_zcode_bashrc_block()
        have = "\n".join(lines[ours_b[0] : ours_e[0] + 1]) + "\n"
        return ("replace" if have != block else "none", hand_line, stray)
    if hand_b:
        return ("hand", hand_line, stray)
    return ("prepend", None, stray)


def _zcode_bashrc_desired(text: str | None) -> tuple[str, str, str]:
    """(new_text, action, note) for ~/.bashrc, without writing.  `text` is the file's content or None
    when it does not exist.  An existing file keeps its bytes outside the changed region (its mode is
    the caller's to preserve); a file that does not exist is born with a one-line header plus the block.
    The block goes at the TOP of the file, before any early interactivity guard or PATH loop, because
    the CLI's snapshot bake and an interactive shell both must see the shim dir before anything else
    rearranges PATH."""
    block = render_zcode_bashrc_block()
    if text is None:
        header = (
            "# ~/.bashrc: created by fleet_lanes.install_tools so the Z Code Bash-tool seat default has a\n"
            "# home on this host;  the marked block below is all of it.\n"
        )
        return header + block, "create", "created with a minimal header plus the marked block"
    action, hand_line, _stray = _zcode_bashrc_classify(text)
    if action == "none":
        return text, "none", "the marked block is already current"
    lines = text.split("\n")
    if action == "replace":
        begin = f"# --- begin {ZCODE_SEAT_BLOCK_NAME}"
        b = next(i for i, ln in enumerate(lines) if ln.startswith(begin))
        e = next(i for i, ln in enumerate(lines) if ln.startswith(f"# --- end {ZCODE_SEAT_BLOCK_NAME}"))
        new_lines = lines[:b] + block.rstrip("\n").split("\n") + lines[e + 1 :]
        return "\n".join(new_lines), "replace", f"replaced the marked block in place at line {b + 1}"
    if action == "hand":
        b = next(i for i, ln in enumerate(lines) if ln.startswith(ZCODE_SEAT_HAND_BEGIN))
        e = next(i for i, ln in enumerate(lines) if ln.startswith(ZCODE_SEAT_HAND_END))
        base = "\n".join(lines[:b] + lines[e + 1 :])
        return (
            (block + "\n" + base) if base else block,
            "hand",
            f"replaced the hand-written seat block (line {hand_line}) with the marked installer block at the top",
        )
    base = text if text.endswith("\n") else text + "\n"
    return block + "\n" + base, "prepend", "inserted the marked block at the top"


def plan_zcode_seat_default(paths: Paths) -> ZcodeSeatPlan:
    """Read-only: what `apply zcode` writes for the Bash-tool seat default, beside the hooks config plan.
    Missing tools BLOCK the whole artifact set (all-or-nothing), which is a pending state, not a refusal:
    the hooks config is independent of it."""
    resolved: dict[str, str] = {}
    missing: list[str] = []
    for tool in ZCODE_SEAT_TOOLS:
        got = _resolve_zcode_tool(tool, paths)
        if got:
            resolved[tool] = got
        else:
            missing.append(tool)
    d = paths.zcode_seat_bin
    if os.path.islink(d) or (os.path.exists(d) and not os.path.isdir(d)):
        dir_state = "foreign"
    elif not os.path.isdir(d):
        dir_state = "absent"
    elif stat.S_IMODE(os.stat(d).st_mode) != 0o700:
        dir_state = "wrong-mode"
    else:
        dir_state = "ok"
    shims: list[FileStatus] = []
    warnings: list[str] = []
    for tool in ZCODE_SEAT_TOOLS:
        want = (
            render_zcode_seat_shim(tool, resolved[tool]).encode("utf-8")
            if tool in resolved
            else None
        )
        have = _read_regular(os.path.join(d, tool))
        if want is None:
            status = "pending"
        elif have is None:
            status = "new"
        else:
            # Bytes alone do not make a shim current:  verify demands executability (any exec bit), so
            # a byte-identical shim that lost every exec bit is drift a re-apply repairs, never
            # "same".  A tightened but executable mode (say 0750) verifies PASS, so it stays "same"
            # and apply leaves it alone rather than widening it.
            try:
                mode_ok = bool(os.stat(os.path.join(d, tool)).st_mode & 0o111)
            except OSError:
                mode_ok = False
            status = "same" if have == want and mode_ok else "changed"
        shims.append(FileStatus(tool, status))
    blocked = bool(missing)
    if dir_state == "foreign":
        warnings.append(
            f"{d} exists and is a file or a symlink; apply refuses to manage it until it is removed by hand"
        )
    extra = (
        sorted(set(os.listdir(d)) - set(ZCODE_SEAT_TOOLS))
        if os.path.isdir(d) and not os.path.islink(d)
        else []
    )
    if extra:
        warnings.append(
            f"{d} holds entries install_tools does not write (left alone): " + ", ".join(extra)
        )
    bashrc = paths.zcode_bashrc
    kind, raw, bashrc_reason = _zcode_bashrc_read(bashrc)
    bashrc_action, hand_line, stray = "refused", None, []
    if kind == "absent":
        bashrc_action, bashrc_reason = "create", ""
    elif kind == "regular":
        try:
            text = (raw or b"").decode("utf-8")
        except UnicodeDecodeError:
            bashrc_reason = f"{bashrc} is not UTF-8 text; fix or convert it first"
        else:
            try:
                bashrc_action, hand_line, stray = _zcode_bashrc_classify(text)
            except Refused as exc:
                bashrc_reason = str(exc)
            else:
                # The writability check mirrors apply's refusal exactly, but only when a write is
                # actually owed:  a read-only profile whose marked block is already current needs
                # nothing from apply, and calling that refused while the doctor passes it would
                # make plan and the doctor disagree about a healthy host.  A read-only profile
                # that still needs the block is one apply will refuse, so plan reports refused
                # here and never promises a write that cannot happen.
                if bashrc_action != "none" and not stat.S_IMODE(os.stat(bashrc).st_mode) & 0o200:
                    bashrc_action = "refused"
                    bashrc_reason = (
                        f"{bashrc} is read-only (mode {stat.S_IMODE(os.stat(bashrc).st_mode):04o}); "
                        "apply does not override the owner's write protection"
                    )
    current = (
        not blocked
        and dir_state == "ok"
        and all(s.status == "same" for s in shims)
        and bashrc_action == "none"
    )
    if blocked:
        state = "blocked"
    elif current:
        state = "current"
    elif (
        # "new" must mean apply CAN write the whole set from here:  a refused profile or a foreign
        # shim dir is refused by apply, so calling it pending-new would promise a write that never
        # happens;  the REFUSED line and the warnings name those states instead.
        dir_state != "foreign"
        and all(s.status in ("new", "pending") for s in shims)
        and bashrc_action in ("create", "prepend", "hand", "replace")
    ):
        state = "new"
    else:
        state = "stale"
    return ZcodeSeatPlan(
        shim_dir=d,
        bashrc=bashrc,
        state=state,
        missing=missing,
        resolved=resolved,
        shims=shims,
        dir_state=dir_state,
        bashrc_action=bashrc_action,
        bashrc_reason=bashrc_reason,
        hand_line=hand_line,
        stray=stray,
        warnings=warnings,
    )


def _emit_zcode_seat_plan(sp: ZcodeSeatPlan, emit: Callable[[str], None]) -> None:
    """The seat-default section of `plan zcode`, under the hooks-config plan of the same platform."""
    if sp.state == "stale":
        # "a re-apply replaces what differs" is only true when apply may write at all;  name the line
        # that identifies the blocker by its emit label, with no direction word, since both the
        # REFUSED line and the WARNING lines print below this one.
        if sp.bashrc_action == "refused":
            state = "stale (apply refuses to write here; see the REFUSED line)"
        elif sp.dir_state == "foreign":
            state = "stale (apply refuses to write here; see the WARNING line)"
        else:
            state = "stale (a re-apply replaces what differs)"
    else:
        state = sp.state
    emit(f"   seat default (Bash-tool shells): {sp.shim_dir} [{state}]")
    if sp.state == "blocked":
        emit(
            "   seat default BLOCKED, all-or-nothing: "
            + ", ".join(sp.missing)
            + " is not on PATH, so apply writes no shim and no profile block (the hooks config above is independent)"
        )
    for fs in sp.shims:
        target = sp.resolved.get(fs.rel)
        emit(
            f"   seat default {fs.status:<8} {sp.shim_dir}/{fs.rel}"
            + (f"  (exec {target})" if target else "")
        )
    emit(f"   seat default bashrc {sp.bashrc} [{sp.bashrc_action}]")
    if sp.bashrc_action == "refused":
        emit(f"   seat default REFUSED: {sp.bashrc_reason}")
    if sp.hand_line is not None:
        emit(
            f"   seat default: the hand-written seat block at line {sp.hand_line} has no installer mark; "
            "apply replaces it with the marked block (the hand PATH entry inside the existing loop is "
            "left alone and made redundant by the block's front prepend)"
        )
    for ln in sp.stray:
        emit(f"   seat default: outside the managed block, LEFT ALONE: {ln}")
    for w in sp.warnings:
        emit(f"   seat default WARNING: {w}")


def apply_zcode_seat_default(paths: Paths) -> Result:
    """Write the Bash-tool seat default:  the shim dir (all four shims or none) and the marked ~/.bashrc
    block.  The two are one artifact set:  a tool off PATH skips the whole set (a PATH-fronted dir with
    a hole in it would be worse than none), and a profile the tool cannot manage safely skips it too.
    Every refusable condition is decided BEFORE the first byte is written, so a skipped result means
    nothing was written.  A shim is rewritten when its bytes drift or it has no exec bit left (verify
    demands executability, so a byte-identical shim with no exec bit is drift);  the rewrite lands
    0755, and a tightened but executable mode is left alone rather than widened.  Idempotent:  a
    second apply finds the shims byte-identical and executable and the block current and writes
    nothing."""
    t = "zcode"
    resolved: dict[str, str] = {}
    missing: list[str] = []
    for tool in ZCODE_SEAT_TOOLS:
        got = _resolve_zcode_tool(tool, paths)
        if got:
            resolved[tool] = got
        else:
            missing.append(tool)
    if missing:
        return Result(
            t,
            "skipped",
            "the seat default needs every fleet tool on PATH (missing: "
            + ", ".join(missing)
            + "); no shim and no profile block was written",
        )
    d = paths.zcode_seat_bin
    if os.path.islink(d):
        return Result(t, "refused", f"{d} is a symlink; nothing written")
    if os.path.exists(d) and not os.path.isdir(d):
        return Result(t, "refused", f"{d} exists and is not a directory; nothing written")
    bashrc = paths.zcode_bashrc
    # The one shared verdict on the profile:  a symlink, a non-regular file, or anything this process
    # cannot read is refused before a single byte is written, replacing an owner file that is not a
    # regular text file is never attempted, and nothing here can disagree with what plan and verify
    # said about the same path.
    kind, raw, reason = _zcode_bashrc_read(bashrc)
    if kind == "unmanageable":
        return Result(t, "refused", f"{reason}; nothing written")
    text: str | None
    try:
        text = None if kind == "absent" else (raw or b"").decode("utf-8")
    except UnicodeDecodeError:
        return Result(t, "refused", f"{bashrc} is not UTF-8 text; nothing written")
    if text is not None:
        mode = stat.S_IMODE(os.stat(bashrc).st_mode)
        if not mode & 0o200:
            return Result(
                t, "refused", f"{bashrc} is read-only (mode {mode:04o}); not overriding the owner's choice"
            )
    try:
        new_text, action, note = _zcode_bashrc_desired(text)
    except Refused as exc:
        return Result(t, "refused", f"{exc}; nothing written")
    try:
        os.makedirs(d, exist_ok=True)
        os.chmod(d, 0o700)
        shim_written: list[str] = []
        for tool in ZCODE_SEAT_TOOLS:
            want = render_zcode_seat_shim(tool, resolved[tool]).encode("utf-8")
            path = os.path.join(d, tool)
            have = _read_regular(path)
            mode_ok = False
            if have is not None:
                try:
                    mode_ok = bool(os.stat(path).st_mode & 0o111)
                except OSError:
                    mode_ok = False
            # Bytes alone are not the contract:  a shim with no exec bit left verifies FAIL, so the
            # rewrite restores executability (0755) and keeps apply and verify honest with each
            # other;  a tightened but executable mode verifies PASS and is left unwidened.
            if have != want or not mode_ok:
                atomic_write(path, want, 0o755)
                shim_written.append(tool)
        bashrc_written = action != "none"
        if bashrc_written:
            mode = 0o644 if text is None else stat.S_IMODE(os.stat(bashrc).st_mode)
            atomic_write(bashrc, new_text.encode("utf-8"), mode)
    except OSError as exc:
        return Result(t, "failed", f"the seat default is only partly written: {type(exc).__name__}: {exc}")
    if not shim_written and not bashrc_written:
        return Result(t, "unchanged", "the seat default is already current")
    parts: list[str] = []
    if shim_written:
        parts.append(f"wrote {len(shim_written)} shim(s) in {d} ({', '.join(shim_written)})")
    if bashrc_written:
        parts.append(f"bashrc: {note}")
    return Result(t, "installed", "; ".join(parts))


def _check_zcode_seat_text(target: str, name: str, path: str, expected: str) -> Check:
    """_check_text for a seat shim, with the repair command this artifact actually takes:  `apply zcode`
    writes the shims, not `apply tools` (whose stable-dir message the shared helper names)."""
    check = _check_text(target, name, path, expected, True)
    if check.status == "FAIL" and "re-run `apply tools`" in check.detail:
        check.detail = check.detail.replace("re-run `apply tools`", "re-run `apply zcode`")
    return check


def verify_zcode_seat_default(paths: Paths) -> list[Check]:
    """The doctor's half of the seat default:  the dir and its four shims byte-exactly (against what a
    re-apply would write NOW, so a tool that moved since apply reads as the drift it is) with their
    modes, and exactly one current marked block in ~/.bashrc.  When a tool is off PATH the artifact set
    is not managed on this host:  that is a WARN, not a FAIL, so a host without the fleet tools reads
    healthy with the gap named, and never as broken.  A profile apply cannot manage (a symlink, a
    non-regular file, one this process cannot read) is the same kind of honest WARN with the remediation
    named, never a FAIL:  the state is undecidable from the tool's side, and red-forever proves nothing."""
    t = "zcode"
    missing = [tool for tool in ZCODE_SEAT_TOOLS if not _resolve_zcode_tool(tool, paths)]
    if missing:
        return [
            Check(
                t,
                "seat default",
                "WARN",
                "not managed on this host: "
                + ", ".join(missing)
                + " is not on PATH, so `apply zcode` writes no seat shims or profile block",
            )
        ]
    out: list[Check] = []
    d = paths.zcode_seat_bin
    if os.path.islink(d):
        # A symlinked seat dir is a state apply deliberately refuses to manage, so the doctor names
        # the by-hand remediation as a WARN rather than a FAIL:  red-forever on a state the tool will
        # never change proves nothing (the same honesty as the unmanageable-profile case below).
        out.append(
            Check(
                t,
                "seat shim dir",
                "WARN",
                f"{d} is a symlink; apply refuses to manage a symlinked seat dir — remove it by hand and re-run `apply zcode`",
            )
        )
    elif not os.path.isdir(d):
        if os.path.exists(d):
            out.append(
                Check(
                    t,
                    "seat shim dir",
                    "WARN",
                    f"{d} exists and is not a directory; apply refuses to manage it — remove it by hand and re-run `apply zcode`",
                )
            )
        else:
            out.append(Check(t, "seat shim dir", "FAIL", f"{d} is missing; run `apply zcode`"))
    else:
        mode = stat.S_IMODE(os.stat(d).st_mode)
        if mode != 0o700:
            out.append(Check(t, "seat shim dir", "FAIL", f"{d} has mode {mode:04o}, expected 0700"))
        else:
            out.append(Check(t, "seat shim dir", "PASS", f"{d} present, mode 0700"))
        extra = sorted(set(os.listdir(d)) - set(ZCODE_SEAT_TOOLS))
        if extra:
            out.append(
                Check(
                    t,
                    "seat shim dir",
                    "WARN",
                    f"{d} holds entries install_tools does not write (left alone): " + ", ".join(extra),
                )
            )
    for tool in ZCODE_SEAT_TOOLS:
        target = _resolve_zcode_tool(tool, paths)
        assert target is not None  # the missing check above guarantees it
        out.append(
            _check_zcode_seat_text(t, f"shim {tool}", os.path.join(d, tool), render_zcode_seat_shim(tool, target))
        )
    bashrc = paths.zcode_bashrc
    kind, raw, reason = _zcode_bashrc_read(bashrc)
    if kind == "unmanageable":
        # An unmanageable profile is an unmanaged artifact, not a broken install (the same honest WARN
        # the unmanaged-tools case carries):  a symlinked ~/.bashrc is a legitimate setup that apply
        # rightly refuses, and a FAIL here would read as permanently broken on a host nothing can
        # repair from the tool's side.
        out.append(
            Check(
                t,
                "bashrc block",
                "WARN",
                reason
                + "; manage the marked block by hand or make the path a regular file, then re-run `apply zcode`",
            )
        )
    elif kind == "absent":
        out.append(Check(t, "bashrc block", "FAIL", f"{bashrc} does not exist; run `apply zcode`"))
    else:
        try:
            action, hand_line, stray = _zcode_bashrc_classify((raw or b"").decode("utf-8"))
        except UnicodeDecodeError:
            out.append(Check(t, "bashrc block", "FAIL", f"{bashrc} is not UTF-8 text"))
        except Refused as exc:
            out.append(Check(t, "bashrc block", "FAIL", str(exc)))
        else:
            # A read-only profile is apply's refused state, not a broken install:  apply will not
            # override the owner's write protection, so a missing or drifted block there is a WARN
            # with the owner's two choices named, never a FAIL whose `apply zcode` remediation apply
            # would then refuse to run.
            writable = bool(stat.S_IMODE(os.stat(bashrc).st_mode) & 0o200)
            readonly_note = (
                f"{bashrc} is read-only (mode {stat.S_IMODE(os.stat(bashrc).st_mode):04o}); "
                "apply does not override the owner's write protection — "
                "chmod u+w and re-run `apply zcode`, or manage the marked block by hand"
            )
            if action == "none":
                out.append(Check(t, "bashrc block", "PASS", f"one current marked block in {bashrc}"))
            elif not writable:
                out.append(Check(t, "bashrc block", "WARN", readonly_note))
            elif action == "replace":
                out.append(
                    Check(
                        t,
                        "bashrc block",
                        "FAIL",
                        f"the marked block in {bashrc} differs from what this install_tools writes; re-run `apply zcode`",
                    )
                )
            else:  # prepend or hand
                why = (
                    f"the hand-written seat block at line {hand_line} would be replaced"
                    if action == "hand"
                    else "no marked block at the top"
                )
                out.append(
                    Check(t, "bashrc block", "FAIL", f"no current marked block in {bashrc} ({why}); run `apply zcode`")
                )
            if stray:
                out.append(
                    Check(
                        t,
                        "stray seat lines",
                        "WARN",
                        f"{bashrc} sets a seat outside the managed block (left alone; the shim guard makes a "
                        "second declaration harmless): " + "; ".join(stray),
                    )
                )
    return out


# --------------------------------------------------------------------------- fx: no hook surface (UNSUPPORTED, with a prepared control)


def render_fx_compensating_control() -> str:
    """The prepared fx compensating control, as JSON for the owner to merge into ~/.fx/settings.json by hand.
    It is a static permission.bash deny list over the temp-destination shapes guard.py proves, plus permission_mode
    off yolo.  The top-level `*` rule asks for every other call, so the deny list is the only thing that blocks
    and nothing else is silently allowed.  It cannot resolve d=$(mktemp -d), cannot read a repo's fleet status, and
    cannot see a bash -c layer."""
    roots = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp")
    phrases = ("git clone", "gh repo clone", "git worktree add", "git worktree move", "git archive")
    bash: dict[str, str] = {}
    for phrase in phrases:
        for root in roots:
            bash[f"*{phrase}* {root}/*"] = "deny"
    doc = {"permission_mode": "ask", "permission": {"*": "ask", "bash": bash}}
    return json.dumps(doc, indent=2) + "\n"


# --------------------------------------------------------------------------- command line


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        sys.stderr.write(f"{self.prog}: error: {message}\n")
        raise SystemExit(EXIT_USAGE)


def _build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="python3 -m fleet_lanes.install_tools", description=__doc__.split("\n\n")[0])
    p.add_argument(
        "--self-test",
        action="store_true",
        help="build a temp fake home, apply, verify, corrupt the guard, and assert verify FAILS",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=PROBE_TIMEOUT_S,
        help="seconds per probe subprocess (default 5)",
    )
    p.add_argument(
        "--no-minimal-path",
        action="store_true",
        help="skip the second probe run under PATH=/usr/bin:/bin:/usr/sbin:/sbin",
    )
    sub = p.add_subparsers(dest="cmd", parser_class=_Parser)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument(
            "--home",
            default=None,
            help="home directory to read and write (default $HOME; must be an existing, non-empty path)",
        )
        sp.add_argument(
            "--stable-dir", default=None, help="stable dir (default <home>/apps/lane-tools)"
        )
        sp.add_argument(
            "--timeout", type=float, default=argparse.SUPPRESS, help="seconds per probe subprocess"
        )
        sp.add_argument(
            "--no-minimal-path",
            action="store_true",
            default=argparse.SUPPRESS,
            help="skip the second probe run under PATH=/usr/bin:/bin:/usr/sbin:/sbin",
        )

    def sourcing(sp: argparse.ArgumentParser) -> None:
        sp.add_argument(
            "--source",
            default=None,
            help="directory that contains fleet_lanes/ (default: this checkout)",
        )
        sp.add_argument(
            "--registry", default=None, help="fleet-apps.json to install (default: the source's)"
        )
        sp.add_argument(
            "--sha",
            default=None,
            help="source git sha to record in VERSION (default: git rev-parse HEAD)",
        )

    def no_shim_link(sp: argparse.ArgumentParser) -> None:
        sp.add_argument(
            "--no-git-shim-link",
            action="store_true",
            help="tools: do not link the git shim as <home>/.local/bin/git (plan and apply leave that path alone, "
            "and verify does not check it; a host that wants the shim off PATH says so here)",
        )

    def writing(sp: argparse.ArgumentParser) -> None:
        sp.add_argument(
            "--replace-extra",
            action="store_true",
            help="tools: also delete files in an existing lane-tools dir that this tool never writes (the dir must still be one it wrote)",
        )
        no_shim_link(sp)
        sp.add_argument(
            "--follow-symlinks",
            action="store_true",
            help="platforms: write through a config symlink that resolves outside --home",
        )
        sp.add_argument(
            "--dsh",
            default=None,
            metavar="PATH",
            help="clutch: the pinned engine binary for the --dump-config proof (default "
            "~/apps/clutch-runtime/node_modules/.bin/dsh)",
        )
        sp.add_argument(
            "--no-dsh-check",
            action="store_true",
            help="clutch: write the patch without the engine proof (an empty or broken patch stops the "
            "engine at its next start)",
        )
        sp.add_argument(
            "--no-kimi-check",
            action="store_true",
            help="kimi: write the entry without `kimi doctor` (needed only when no kimi binary is found)",
        )

    sp = sub.add_parser(
        "plan", help="read-only: show the files, shims, and the JSON merge as a diff"
    )
    common(sp)
    sourcing(sp)
    writing(sp)
    sp.add_argument(
        "targets",
        nargs="*",
        help="tools, a platform, or all (default: all, plus muse, clutch and kimi listed)",
    )
    sp.add_argument(
        "--fail-if-not-current",
        action="store_true",
        help="exit 1 when the tools package is not current (a probe for mac-deploy; plan stays read-only)",
    )
    sp = sub.add_parser(
        "apply", help="install tools and/or wire the hook into platforms, then verify"
    )
    common(sp)
    sourcing(sp)
    writing(sp)
    sp.add_argument("--no-verify", action="store_true", help="do not run verify after applying")
    sp.add_argument(
        "--strict",
        action="store_true",
        help="treat a WARN (for example Codex trust pending) as a failure",
    )
    sp.add_argument("targets", nargs="*", help="tools, a platform, or all (required)")
    sp = sub.add_parser("verify", help="prove the installed hooks deny and allow correctly")
    common(sp)
    no_shim_link(sp)
    sp.add_argument(
        "--strict",
        action="store_true",
        help="treat a WARN (for example Codex trust pending) as a failure",
    )
    sp.add_argument("targets", nargs="*", help="tools, a platform, or all (default: all)")
    return p


def _expand(raw: Sequence[str], default: Sequence[str]) -> tuple[list[str], set[str]]:
    """(ordered targets, explicitly named targets).  `all` is tools plus every supported platform plus the ones marked
    `in_all` (MiniMax Code).  `mm` is `minimax`."""
    valid = {"tools", "all"} | set(PLATFORM_ORDER) | set(PLATFORM_ALIASES)
    for n in raw:
        if n not in valid:
            raise SystemExit(
                _usage_error(
                    f"unknown target {n!r}; choose from tools, all, {', '.join(PLATFORM_ORDER)} "
                    f"(or {', '.join(PLATFORM_ALIASES)})"
                )
            )
    names = [PLATFORM_ALIASES.get(n, n) for n in (list(raw) or list(default))]
    explicit = {n for n in names if n != "all"} if raw else set()
    want: set[str] = set()
    for n in names:
        if n == "all":
            want.update(("tools",) + ALL_KEYS)
        else:
            want.add(n)
    order = [k for k in ("tools",) + PLATFORM_ORDER if k in want]
    return order, {PLATFORM_ALIASES.get(n, n) for n in explicit}


def _usage_error(message: str) -> int:
    sys.stderr.write(f"python3 -m fleet_lanes.install_tools: error: {message}\n")
    return EXIT_USAGE


def _resolve_home(args: argparse.Namespace) -> str:
    """The home to read and write.  Only an ABSENT --home means $HOME: an empty one (`--home "$UNSET"`) is a
    usage error, so a script bug can never fall through to the real home, and the home must exist so a typo
    cannot create a tree."""
    if args.home is None:
        env = os.environ.get("HOME")
        if env is None:
            home = os.path.expanduser("~")
        elif not env.strip():
            raise SystemExit(_usage_error("HOME is set but empty; pass --home DIR"))
        else:
            home = env
        what = "HOME"
    else:
        if not args.home.strip():
            raise SystemExit(_usage_error("--home must not be empty"))
        home = os.path.expanduser(args.home)
        what = "--home"
    if not os.path.isdir(home):
        raise SystemExit(_usage_error(f"{what} {home} is not an existing directory"))
    if os.path.realpath(home) == os.sep:
        raise SystemExit(
            _usage_error(f"{what} resolves to /; refusing to use the filesystem root as a home")
        )
    return home


def _resolve_stable(args: argparse.Namespace) -> str | None:
    if args.stable_dir is None:
        return None
    if not args.stable_dir.strip():
        raise SystemExit(_usage_error("--stable-dir must not be empty"))
    return os.path.expanduser(args.stable_dir)


def _print_checks(checks: Sequence[Check], emit: Callable[[str], None]) -> None:
    for c in checks:
        emit(c.line())


def _verify_targets(
    targets: Sequence[str],
    explicit: set[str],
    paths: Paths,
    *,
    timeout: float,
    minimal_path: bool,
    strict: bool,
    emit: Callable[[str], None],
    git_shim_link: bool = True,
) -> int:
    all_checks: list[Check] = []
    for tgt in targets:
        got = (
            verify_tools(paths, timeout=timeout, git_shim_link=git_shim_link)
            if tgt == "tools"
            else verify_platform(PLATFORMS[tgt], paths, timeout=timeout, minimal_path=minimal_path)
        )
        # A platform that is not installed is a skip when reached through `all`, a FAIL when named.
        if tgt != "tools" and tgt in explicit and len(got) == 1 and got[0].status == "SKIP":
            got = [Check(got[0].target, got[0].name, "FAIL", got[0].detail + " (named explicitly)")]
        _print_checks(got, emit)
        all_checks.extend(got)
    fails = sum(1 for c in all_checks if c.status == "FAIL")
    warns = sum(1 for c in all_checks if c.status == "WARN")
    passes = sum(1 for c in all_checks if c.status == "PASS")
    skipped = sum(1 for c in all_checks if c.status == "SKIP")
    emit(
        f"verify: {passes} PASS, {fails} FAIL, {warns} WARN, {skipped} SKIP"
        + (
            "  -> NOT HEALTHY"
            if fails or (strict and warns)
            else ("  -> healthy" + (" (see WARN)" if warns else ""))
        )
    )
    return EXIT_FAIL if fails or (strict and warns) else EXIT_OK


def _printable(line: str) -> str:
    """A generated line with every non-ASCII character spelled <U+XXXX>, so the plan prints on any terminal."""
    return re.sub(r"[^\x00-\x7f]", lambda m: f"<U+{ord(m.group()):04X}>", line)


def _emit_muse_plan(
    plat: Platform, mp: MusePlan, paths: Paths, emit: Callable[[str], None]
) -> None:
    emit(f"== {plat.key}  {plat.label}  {mp.bundle}  [plugin bundle {mp.state}]")
    emit(
        "   Muse Code takes hooks from a plugin, not from settings.json.  The bundle and the seat shim are part of the "
        "stable copy, written atomically with the rest by `apply tools`; `apply muse` runs that same install (an "
        "unchanged copy is left alone), then prints the OWNER ACTIONS.  Nothing else is written for muse."
    )
    for fs in mp.files:
        emit(f"   {fs.status:<8} {fs.rel}")
    for w in mp.warnings:
        emit(f"   WARNING: {w}")
    emit(
        "   OWNER ACTIONS (yours to run; this tool never edits Muse's config, and the only muse it runs is "
        "`muse plugins validate` in verify, confined to a throwaway HOME):"
    )
    for i, action in enumerate(mp.actions, 1):
        emit(f"     {i}. {action}")
    emit(f"   note: {MUSE_EXPERIMENTAL_ENV}=1 may have to be set for plugins to load (UNVERIFIED).")
    emit(
        f"   muse-seat: run {paths.muse_seat} instead of `muse` to start Muse Code as seat {MUSE_SEAT_TAG} "
        f"(it sets AGENT_SEAT={MUSE_SEAT_TAG} and AGENT_TAG={MUSE_SEAT_TAG}, then runs the real muse found on PATH; "
        "it refuses when there is none, or when that one is itself)."
    )
    emit(f"   manifest {paths.muse_manifest}:")
    for ln in mp.manifest_text.splitlines():
        emit(f"     | {ln}")
    emit(f"   hook wrapper {paths.muse_wrapper}:")
    for ln in mp.wrapper_text.splitlines():
        emit(f"     | {_printable(ln)}")
    emit(f"   shim {paths.muse_seat}:")
    for ln in mp.seat_text.splitlines():
        emit(f"     | {ln}")
    for n in plat.notes:
        emit(f"   note: {n}")
    for u in plat.unverified:
        emit(f"   UNVERIFIED: {u}")


def _emit_minimax_plan(
    plat: Platform, mp: MinimaxPlan, paths: Paths, emit: Callable[[str], None], *, explicit: bool
) -> bool:
    """Print the plan of the MiniMax Code plugin.  True when it is a failure (a refusal, or a skip of a named target)."""
    emit(f"== {plat.key}  {plat.label}  {mp.bundle}  [{mp.state}]")
    if mp.state in ("skip", "refuse"):
        emit(f"   {mp.state.upper()}: {mp.reason}")
        return mp.state == "refuse" or (explicit and mp.state == "skip")
    emit(
        "   MiniMax Code takes hooks from a local plugin: a REAL directory under ~/.minimax/plugins (a symlink is skipped), "
        "enabled by default; `apply minimax` runs `apply tools` first (the fleet hook lives in the stable dir), then "
        "installs a probed stage with one rename or an atomic exchange; updates retain the old plugin in an owner-only "
        "backup directory outside plugins/."
    )
    emit(f"   command: {mp.command}")
    for fs in mp.files:
        emit(f"   {fs.status:<8} {fs.rel}")
    for n in mp.notes:
        emit(f"   {n}")
    emit(f"   {MINIMAX_MANIFEST_FILE}:")
    for ln in mp.manifest_text.splitlines():
        emit(f"     | {ln}")
    emit(f"   {MINIMAX_HOOKS_FILE}:")
    for ln in mp.hooks_text.splitlines():
        emit(f"     | {ln}")
    for n in plat.notes:
        emit(f"   note: {n}")
    for u in plat.unverified:
        emit(f"   UNVERIFIED: {u}")
    return False


def _emit_copilot_plan(
    plat: Platform, cp: CopilotPlan, emit: Callable[[str], None], *, explicit: bool
) -> bool:
    """Print the plan of the Copilot CLI hooks file.  True when it is a failure."""
    emit(f"== {plat.key}  {plat.label}  {cp.path}  [{cp.state}]")
    if cp.state in ("skip", "refuse"):
        emit(f"   {cp.state.upper()}: {cp.reason}")
        return cp.state == "refuse" or (explicit and cp.state == "skip")
    emit(
        "   Copilot CLI loads *.json under ~/.copilot/hooks.  This is a NEW fleet-owned file; "
        "~/.copilot/settings.json and agent-hook-otlp.json are never touched."
    )
    emit(f"   command: {cp.command}")
    for ln in cp.text.splitlines():
        emit(f"     | {ln}")
    for n in cp.notes:
        emit(f"   {n}")
    for n in plat.notes:
        emit(f"   note: {n}")
    for u in plat.unverified:
        emit(f"   UNVERIFIED: {u}")
    return False


def _emit_opencode_plan(
    plat: Platform, op: OpencodePlan, emit: Callable[[str], None], *, explicit: bool, paths: Paths | None = None
) -> bool:
    """Print the plan of the OpenCode plugin guard, for the account's own config root and each other engine's on the host.
    True when it is a failure."""
    emit(f"== {plat.key}  {plat.label}  {op.config}  [{op.state}]")
    if op.state in ("skip", "refuse"):
        emit(f"   {op.state.upper()}: {op.reason}")
    else:
        emit(
            "   OpenCode has no config hooks key.  The plugin array entry below is the only change to opencode.json; "
            "no other key of that file is printed, and a backup is owner-only (0600)."
        )
        emit(f"   plugin entry (absolute path): {op.entry}")
        emit(f"   plugin file in the stable dir: {OPENCODE_PLUGIN_FILE} (written by `apply tools`)")
        for ln in op.plugin_text.splitlines():
            emit(f"     | {ln}")
    # Other OpenCode engines on this host:  one line per row of OPENCODE_ENGINES, whether or not the engine is here.
    managed = {r.root.label for r in op.engines} | {r.label for r in op.other}
    for engine in OPENCODE_ENGINES:
        if engine.label not in managed:
            looked = (
                os.path.join(paths.apps_dir, *engine.config_dir.split("/"))
                if paths
                else f"<apps>/{engine.config_dir}"
            )
            emit(f"   engine [{engine.label}]: not on this host (no {looked})")
    for root in op.other:
        emit(
            f"   engine [{root.label}]  {root.config}  [shared]  this session's own config root is that engine's; "
            "it is planned once, as the account's own"
        )
    for r in op.engines:
        emit(f"   engine [{r.root.label}]  {r.root.config}  [{r.state}]")
        if r.reason:
            emit(f"      {r.state.upper()}: {r.reason}")
        for n in r.notes:
            emit(f"      {n}")
    if op.engines or op.other:
        emit(
            "   Each engine row is the same `plugins` entry in that engine's own opencode.json (created with only that "
            "key when absent; every other key kept; a backup first).  The engine's HOME has its own mode file or none:  "
            "`verify opencode` reports what the guard covers there."
        )
    for n in op.notes:
        emit(f"   {n}")
    for n in plat.notes:
        emit(f"   note: {n}")
    for u in plat.unverified:
        emit(f"   UNVERIFIED: {u}")
    return op.action == "refuse" or (explicit and op.action == "skip")


def _emit_fx_plan(plat: Platform, emit: Callable[[str], None]) -> bool:
    """Print the fx blocker and the prepared compensating control.  Nothing is written, ever."""
    emit(f"== {plat.key}  {plat.label}  ~/.fx/settings.json  [unsupported]")
    emit(f"   {FX_BLOCKER}.")
    emit("   prepared compensating control (reviewable; merge by hand only after Jay approves it):")
    for ln in render_fx_compensating_control().splitlines():
        emit(f"     | {ln}")
    emit(
        "   apply path: Jay merges that JSON into ~/.fx/settings.json (moving permission_mode off yolo), then "
        "runs `install_tools verify fx`, which stays FAIL UNSUPPORTED until Jay also approves an exception or a "
        "real hook surface exists.  This tool never writes ~/.fx."
    )
    for n in plat.notes:
        emit(f"   note: {n}")
    for u in plat.unverified:
        emit(f"   UNVERIFIED: {u}")
    return False


def _emit_block_plan(
    plat: Platform, paths: Paths, emit: Callable[[str], None], *, explicit: bool
) -> bool:
    """Print the plan of a block platform.  True when it is a failure (a refusal, or a skip of a named target)."""
    bp = plan_block(plat, paths)
    emit(f"== {plat.key}  {plat.label}  {bp.path}  [{bp.action if bp.state == 'ok' else bp.state}]")
    if bp.state != "ok":
        emit(f"   {'REFUSE' if bp.state == 'refuse' else 'SKIP'}: {bp.reason}")
    else:
        emit(f"   command: {bp.command}")
        emit(
            f"   the block `{BLOCK_NAME}` ({bp.action}); "
            + ("nothing outside it is touched:" if not bp.notes else "see the notes:")
        )
        for ln in MB.render_block(BLOCK_NAME, BLOCK_TOOL, bp.body):
            emit(f"     + {ln}")
        for n in bp.notes:
            emit(f"   note: {n}")
        if plat.key == "clutch":
            emit(f"   hooks file {paths.clutch_hooks} (written by `apply tools`):")
            for ln in render_clutch_hooks(paths.stable).splitlines():
                emit(f"     | {ln}")
    for n in plat.notes:
        emit(f"   note: {n}")
    for u in plat.unverified:
        emit(f"   UNVERIFIED: {u}")
    return bp.state == "refuse" or (explicit and bp.state == "skip")


def _cmd_plan(args: argparse.Namespace, emit: Callable[[str], None]) -> int:
    home = _resolve_home(args)
    paths = host_paths(home, _resolve_stable(args))
    targets, explicit = _expand(args.targets, ("all", "muse", "clutch", "kimi"))
    src = resolve_source(args.source, args.registry, args.sha)
    rc = EXIT_OK
    emit(
        f"plan (read-only)  home={paths.home}  stable={paths.stable}  source={src.scripts_dir}  sha={src.sha}"
    )
    for tgt in targets:
        emit("")
        if tgt == "tools":
            try:
                tp = plan_tools(src, paths, replace_extra=args.replace_extra)
            except Refused as exc:
                emit(f"== tools  REFUSE: {exc}")
                rc = EXIT_FAIL
                continue
            emit(f"== tools  stable dir {tp.stable}  [{tp.state}]")
            for fs in tp.files:
                if fs.status not in ("same", "stale"):
                    emit(f"   {fs.status:<8} {fs.rel}")
            same = sum(1 for fs in tp.files if fs.status == "same")
            emit(
                f"   {same} file(s) already identical; the whole dir is replaced atomically (stage, probe, swap)"
            )
            stale = [fs.rel for fs in tp.files if fs.status == "stale"]
            if stale and not tp.problems:
                emit(
                    f"   WILL DELETE {len(stale)} file{'' if len(stale) == 1 else 's'} the new copy does not contain:"
                )
                for rel in stale[:20]:
                    emit(f"     {rel}")
                if len(stale) > 20:
                    emit(f"     ... and {len(stale) - 20} more")
            emit("   VERSION would read:")
            for ln in tp.version_text.splitlines():
                emit(f"     {ln}")
            emit(
                "   the shims run `/usr/bin/env python3 -I`; the minimum is Python 3.9 (macOS /usr/bin/python3), "
                "and a GUI-launched app may resolve python3 under PATH=/usr/bin:/bin only"
            )
            emit(f"   shim {paths.hook_shim}:")
            for ln in tp.hook_shim_text.splitlines():
                emit(f"     | {_printable(ln)}")
            if tp.facts.words:
                emit(
                    f"   prefilter: derived from guard.py _TRIGGER ({len(tp.facts.words)} words: {', '.join(tp.facts.words)}), "
                    f"the JSON \\u escape and {len(tp.facts.lookalikes)} non-ASCII lookalike letter(s); a payload over "
                    f"{tp.facts.max_chars or 'any size'} characters skips it.  A benign Bash call exits in the shell, "
                    "without starting Python"
                )
            if tp.facts.words:
                emit(
                    f"   fleet-guard-hook prefilter: the same words plus the secret guard's ({len(SECRET_WORDS)} words: "
                    f"{', '.join(SECRET_WORDS)}; and a `ps` followed by white space), so an ordinary Bash call exits in the "
                    "shell for both guards"
                )
            for w in tp.warnings:
                emit(f"   WARNING: {w}")
            emit(
                f"   Muse Code files (written with the rest, swapped in atomically): {MUSE_SEAT_NAME}, "
                f"{MUSE_PLUGIN_DIR}/ (see `plan muse`)"
            )
            if tp.lane_shim_state == "foreign":
                emit(
                    f"   shim {paths.lane_shim}: LEFT ALONE, it is {tp.lane_detail}; the stable dir and hook still install"
                )
            elif tp.lane_shim_text is None:
                emit(
                    f"   shim {paths.lane_shim}: SKIPPED, the source package has no {LANE_MODULE}"
                    + (
                        "; a stale generated lane shim would be removed"
                        if tp.lane_shim_state == "stale"
                        else ""
                    )
                )
            else:
                emit(f"   shim {paths.lane_shim} [{tp.lane_shim_state}]:")
                for ln in tp.lane_shim_text.splitlines():
                    emit(f"     | {ln}")
            # The git shim link:  what `apply tools` would do at <home>/.local/bin/git, which is what puts the shim on PATH.
            link = paths.git_shim_link
            if args.no_git_shim_link:
                emit(f"   git shim link {link}: SKIPPED, --no-git-shim-link (nothing there is made, replaced or removed)")
            elif tp.git_link_state == GIT_LINK_ABSENT:
                emit(
                    f"   git shim link {link}: NONE, {tp.git_link_detail}; that folder is what puts a link on PATH, "
                    "and this tool never creates it (README, Placement: Git shim)"
                )
            elif tp.git_link_state == GIT_LINK_NOSHIP:
                emit("   git shim link: NONE, the source ships no fleet_lanes/shims/git, so there is nothing to link")
            elif tp.git_link_state == GIT_LINK_SAME:
                emit(f"   git shim link {link} -> {paths.git_shim}: already ours")
            elif tp.git_link_state == GIT_LINK_NEW:
                emit(f"   git shim link {link} -> {paths.git_shim}: would be made")
            elif tp.git_link_state == GIT_LINK_STALE:
                emit(
                    f"   git shim link {link} -> {paths.git_shim}: would replace {tp.git_link_detail}"
                )
            for prob in tp.problems:
                emit(f"   REFUSE: {prob}")
                rc = EXIT_FAIL
            if not args.no_git_shim_link and tp.git_link_state == GIT_LINK_FOREIGN:
                emit(
                    f"   REFUSE: {link} is {tp.git_link_detail}, which is not this tool's link; the git shim link "
                    "is not made and that file is left alone (move it aside, or pass --no-git-shim-link)"
                )
                rc = EXIT_FAIL
            if args.fail_if_not_current and (
                tp.state != "current"
                or tp.lane_shim_state not in ("same", "skipped", "foreign")
                or (
                    not args.no_git_shim_link
                    and tp.git_link_state in (GIT_LINK_NEW, GIT_LINK_STALE)
                )
            ):
                rc = EXIT_FAIL
            continue
        plat = PLATFORMS[tgt]
        if plat.key == "fx":
            _emit_fx_plan(plat, emit)
            continue
        if plat.kind == "plugin":
            if plat.key == "opencode":
                if _emit_opencode_plan(
                    plat,
                    plan_opencode(paths, follow_symlinks=args.follow_symlinks),
                    emit,
                    explicit=tgt in explicit,
                    paths=paths,
                ):
                    rc = EXIT_FAIL
            else:
                _emit_muse_plan(plat, plan_muse(src, paths), paths, emit)
            continue
        if plat.kind == "block":
            if _emit_block_plan(plat, paths, emit, explicit=tgt in explicit):
                rc = EXIT_FAIL
            continue
        if plat.kind == "bundle":
            if plat.key == "copilot":
                if _emit_copilot_plan(
                    plat,
                    plan_copilot(paths, follow_symlinks=args.follow_symlinks),
                    emit,
                    explicit=tgt in explicit,
                ):
                    rc = EXIT_FAIL
            elif _emit_minimax_plan(
                plat,
                plan_minimax(paths, follow_symlinks=args.follow_symlinks),
                paths,
                emit,
                explicit=tgt in explicit,
            ):
                rc = EXIT_FAIL
            continue
        pp = plan_platform(plat, paths, follow_symlinks=args.follow_symlinks)
        emit(f"== {plat.key}  {plat.label}  {pp.path}  [{pp.action}]")
        if pp.link:
            emit(f"   {pp.link}")
        if pp.reason:
            emit(f"   {pp.reason}")
        if pp.action not in ("unsupported", "skip", "refuse"):
            emit(f"   command: {pp.command}")
        if pp.hidden:
            one = pp.hidden == 1
            emit(
                f"   {pp.hidden} other hook{'' if one else 's'} under {pp.label} {'is' if one else 'are'} "
                "left untouched and not shown"
            )
        for ln in pp.diff:
            emit(f"   {ln}")
        for n in pp.notes + list(plat.notes):
            emit(f"   note: {n}")
        for u in plat.unverified:
            emit(f"   UNVERIFIED: {u}")
        if plat.key == "zcode":
            _emit_zcode_seat_plan(plan_zcode_seat_default(paths), emit)
        if pp.action == "refuse" or (tgt in explicit and pp.action in ("unsupported", "skip")):
            rc = EXIT_FAIL
    return rc


def _cmd_apply(args: argparse.Namespace, emit: Callable[[str], None]) -> int:
    if not args.targets:
        return _usage_error("apply needs a target: tools, a platform, or all")
    home = _resolve_home(args)
    paths = host_paths(home, _resolve_stable(args))
    targets, explicit = _expand(args.targets, ())
    wired = [
        t
        for t in targets
        if PLATFORMS.get(t) is not None and PLATFORMS[t].kind in ("plugin", "block", "bundle")
    ]
    if wired and "tools" not in targets:
        # The Muse bundle, the fleet hook shim and Clutch's hooks.json are part of the stable copy, so `apply muse`,
        # `apply clutch` and `apply kimi` write them the only way they are written: with the rest of the stable
        # copy, through the same stage, probe and swap.  An unchanged copy stays untouched.  `apply minimax` needs the
        # stable fleet hook the same way: its plugin directory only points at it.
        targets.insert(targets.index(wired[0]), "tools")
    minimal = not args.no_minimal_path
    link = not args.no_git_shim_link
    results: list[Result] = []
    for tgt in targets:
        if tgt == "tools":
            res = apply_tools(
                resolve_source(args.source, args.registry, args.sha),
                paths,
                timeout=args.timeout,
                minimal_path=minimal,
                emit=emit,
                replace_extra=args.replace_extra,
                git_shim_link=link,
            )
        else:
            # Never `shim_proven`: each platform's own command is probed right now, in every run.
            res = apply_platform(
                PLATFORMS[tgt],
                paths,
                timeout=args.timeout,
                minimal_path=minimal,
                follow_symlinks=args.follow_symlinks,
                dsh_bin=getattr(args, "dsh", None),
                check_dsh=not getattr(args, "no_dsh_check", False),
                check_kimi=not getattr(args, "no_kimi_check", False),
            )
        results.append(res)
        emit(res.line())
    failed = [
        r for r in results if not r.ok and not (r.status == "skipped" and r.target not in explicit)
    ]
    rc = EXIT_FAIL if failed else EXIT_OK
    for r in results:
        if r.status in ("added", "updated") and r.target in NEXT_STEPS:
            emit(f"NEXT       {r.target:<12} {NEXT_STEPS[r.target]}")
        if r.target == "muse" and r.ok:
            for i, action in enumerate(muse_owner_actions(paths), 1):
                emit(f"OWNER ACTION {i} {action}")
            emit(
                f"NEXT       muse         {MUSE_EXPERIMENTAL_ENV}=1 may be required for plugins to load (UNVERIFIED)"
            )
    if not args.no_verify:
        todo = [r.target for r in results if r.ok]
        if todo:
            emit("")
            emit("verifying what was just applied ...")
            vrc = _verify_targets(
                todo,
                explicit,
                paths,
                timeout=args.timeout,
                minimal_path=minimal,
                strict=args.strict,
                emit=emit,
                git_shim_link=link,
            )
            rc = max(rc, vrc)
    return rc


def _cmd_verify(args: argparse.Namespace, emit: Callable[[str], None]) -> int:
    home = _resolve_home(args)
    paths = host_paths(home, _resolve_stable(args))
    targets, explicit = _expand(args.targets, ("all", "muse", "clutch", "kimi"))
    return _verify_targets(
        targets,
        explicit,
        paths,
        timeout=args.timeout,
        minimal_path=not args.no_minimal_path,
        strict=args.strict,
        emit=emit,
        git_shim_link=not args.no_git_shim_link,
    )


# --------------------------------------------------------------------------- self-test

_PREFILTER_CLAUSE = re.compile(r"^[ \t]*\*[^\n]*\) ;;[ \t]*\n", re.MULTILINE)


def empty_prefilter(shim_text: str) -> str:
    """The hook shim with every prefilter pattern removed, leaving only the allow-all fall-through
    (which answers Antigravity with an explicit allow decision):  a shim that allows everything without starting
    Python.  For the self-test and the tests, which prove that `verify` fails on exactly that.  Text
    without a prefilter comes back unchanged."""
    return _PREFILTER_CLAUSE.sub("", shim_text)


def _seed_fake_home(home: str) -> None:
    """Platform dirs with the real files' SHAPES and dummy commands."""

    def put(rel: str, doc: object) -> None:
        full = os.path.join(home, *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
            fh.write("\n")

    other = {"type": "command", "command": "/bin/true", "timeout": 3}
    put(
        ".claude/settings.json",
        {
            "env": {"EXAMPLE": "x"},
            "hooks": {
                "PreToolUse": [{"matcher": "Bash", "hooks": [dict(other, statusMessage="dummy")]}]
            },
        },
    )
    put(
        ".codex/hooks.json",
        {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [dict(other)]}]}},
    )
    put(
        ".cursor/hooks.json",
        {
            "version": 1,
            "hooks": {
                "sessionStart": [{"command": "/bin/true", "timeout": 8, "failClosed": False}]
            },
        },
    )
    put(".gemini/config/hooks.json", {"other-hook": {"Stop": [dict(other)], "enabled": True}})
    put(
        ".grok/hooks/imported-from-claude.json",
        {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [dict(other)]}]}},
    )
    put(
        ".zcode/cli/config.json",
        {"hooks": {"events": {"PreToolUse": [{"matcher": "Bash", "hooks": [dict(other)]}]}}},
    )
    os.makedirs(
        os.path.join(home, ".minimax", "plugins"), exist_ok=True
    )  # MiniMax Code: an empty plugins dir
    # Where `apply tools` links the git shim.  Real installs have it on PATH; here it is only a folder in the fake home.
    os.makedirs(os.path.join(home, *USER_BIN_REL), exist_ok=True)


def self_test(
    emit: Callable[[str], None],
    *,
    timeout: float = PROBE_TIMEOUT_S,
    minimal_path: bool = True,
    source: Source | None = None,
) -> int:
    """Apply everything into a temp fake home, verify it, then break the installed guard on purpose and
    require verify to FAIL, then repair it and require verify to pass again.  Prints the non-PASS lines
    of each phase and a count; `verify` prints every line."""
    src = source or resolve_source()
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="lane-tools-selftest-") as tmp:
        home = os.path.join(tmp, "home")
        os.makedirs(home)
        _seed_fake_home(home)
        # The fake home, not the host:  make_paths with an empty env keeps the self-test inside
        # its temp home, where host_paths would follow the host's apps folder (the production
        # one on a server) and the test would write into it.
        paths = make_paths(home, env={})
        emit(f"self-test: fake home {home}")
        res = apply_tools(src, paths, timeout=timeout, minimal_path=minimal_path, emit=emit)
        emit(res.line())
        if not res.ok:
            return EXIT_FAIL
        for key in SUPPORTED_KEYS:
            r = apply_platform(
                PLATFORMS[key], paths, timeout=timeout, minimal_path=minimal_path, shim_proven=True
            )
            emit(r.line())
            if not r.ok:
                failures.append(f"apply {key}: {r.detail}")
        r = apply_platform(
            PLATFORMS["minimax"],
            paths,
            timeout=timeout,
            minimal_path=minimal_path,
            shim_proven=True,
        )
        emit(r.line())
        if not r.ok:
            failures.append(f"apply minimax: {r.detail}")
        targets = ["tools"] + list(SUPPORTED_KEYS) + ["minimax", "muse"]

        def run_verify(label: str, show: tuple) -> tuple[int, list[Check]]:
            checks: list[Check] = []
            for tgt in targets:
                checks.extend(
                    verify_tools(paths, timeout=timeout)
                    if tgt == "tools"
                    else verify_platform(
                        PLATFORMS[tgt], paths, timeout=timeout, minimal_path=minimal_path
                    )
                )
            counts = {
                st: sum(1 for c in checks if c.status == st)
                for st in ("PASS", "FAIL", "WARN", "SKIP")
            }
            emit(
                f"self-test: verify {label}: " + ", ".join(f"{n} {st}" for st, n in counts.items())
            )
            _print_checks([c for c in checks if c.status in show], emit)
            return counts["FAIL"], checks

        fails, fresh = run_verify("after install, expect no FAIL", ("FAIL", "WARN"))
        if fails:
            failures.append(f"verify reported {fails} FAIL on a fresh install")
        # The git shim link is what puts the shim on PATH.  A source that ships the shim must leave the link made, and
        # verify must say so; then a foreign `git` put at the link path must read as a FAIL, never as healthy.
        link = paths.git_shim_link
        ships_shim = os.path.isfile(paths.git_shim)
        if ships_shim != os.path.islink(link):
            failures.append(
                f"the git shim link {link} is {'missing' if ships_shim else 'made'} although the stable copy "
                f"{'ships' if ships_shim else 'does not ship'} shims/git"
            )
        if ships_shim:
            if not any(
                c.target == "tools" and c.name == "git shim link" and c.status == "PASS" for c in fresh
            ):
                failures.append("verify tools did not PASS the git shim link it just made")
            if os.path.islink(link):
                os.unlink(link)
                with open(link, "w", encoding="utf-8") as fh:
                    fh.write("#!/bin/sh\nexec /usr/bin/git \"$@\"\n")  # someone else's git wrapper
                try:
                    _fails, checks = run_verify(
                        "with a foreign git where the shim link belongs, expect FAIL on tools", ("FAIL",)
                    )
                    if not any(
                        c.target == "tools" and c.name == "git shim link" and c.status == "FAIL" for c in checks
                    ):
                        failures.append(
                            "verify tools did NOT notice a foreign git at the shim link: that shim is not on PATH"
                        )
                finally:
                    os.unlink(link)
                    os.symlink(paths.git_shim, link)
        guard = os.path.join(paths.package_dir, "guard.py")
        hidden = guard + ".disabled"
        os.rename(guard, hidden)
        try:
            _fails, checks = run_verify(
                "with guard.py renamed, expect FAIL on every platform", ("FAIL",)
            )
            for key in SUPPORTED_KEYS + ("minimax", "muse"):
                if not any(
                    c.target == key and c.name.startswith("deny/") and c.status == "FAIL"
                    for c in checks
                ):
                    failures.append(
                        f"verify did NOT fail {key} with the guard module renamed: a broken install would read as healthy"
                    )
            if not any(c.target == "tools" and c.status == "FAIL" for c in checks):
                failures.append("verify tools did not notice the missing module")
        finally:
            os.rename(hidden, guard)
        fails, _ = run_verify("after repair, expect no FAIL", ("FAIL",))
        if fails:
            failures.append(f"verify reported {fails} FAIL after the guard was restored")
        # The prefilter in the hook shim decides before Python starts, so a shim whose patterns match nothing
        # allows everything.  verify has to catch that too.
        shim_bytes = _read_bytes(paths.hook_shim)
        broken = empty_prefilter(shim_bytes.decode("utf-8"))
        if broken.encode("utf-8") == shim_bytes:
            failures.append("the hook shim has no prefilter to empty, so this phase could not run")
        else:
            with open(paths.hook_shim, "wb") as fh:
                fh.write(broken.encode("utf-8"))
            try:
                _fails, checks = run_verify(
                    "with the prefilter patterns emptied, expect FAIL on every platform", ("FAIL",)
                )
                for key in SUPPORTED_KEYS:
                    if not any(
                        c.target == key and c.name.startswith("deny/") and c.status == "FAIL"
                        for c in checks
                    ):
                        failures.append(
                            f"verify did NOT fail {key} with the prefilter emptied: a shim that allows everything would read as healthy"
                        )
                if not any(c.target == "tools" and c.status == "FAIL" for c in checks):
                    failures.append("verify tools did not notice the edited hook shim")
            finally:
                with open(paths.hook_shim, "wb") as fh:
                    fh.write(shim_bytes)
        fails, _ = run_verify("after the second repair, expect no FAIL", ("FAIL",))
        if fails:
            failures.append(f"verify reported {fails} FAIL after the hook shim was restored")
        # The fleet hook (Muse Code's plugin) is a second path to the same proof: an allow-everything fleet shim must
        # make verify muse FAIL, and so must a stable copy that lost the secret guard.
        fleet_bytes = _read_bytes(paths.fleet_shim)
        with open(paths.fleet_shim, "wb") as fh:
            fh.write(b"#!/bin/sh\nexit 0\n")
        try:
            _fails, checks = run_verify(
                "with the fleet hook shim allowing everything, expect FAIL on muse", ("FAIL",)
            )
            for key in ("muse",):
                if not any(
                    c.target == key and c.name.startswith("deny/") and c.status == "FAIL"
                    for c in checks
                ):
                    failures.append(
                        f"verify did NOT fail {key} with an allow-everything fleet hook: a broken plugin path would read as healthy"
                    )
            if not any(c.target == "tools" and c.status == "FAIL" for c in checks):
                failures.append("verify tools did not notice the edited fleet hook shim")
        finally:
            with open(paths.fleet_shim, "wb") as fh:
                fh.write(fleet_bytes)
        # ...and so must a fleet shim whose prefilter patterns were emptied: it would allow every call in `sh`
        emptied = empty_prefilter(fleet_bytes.decode("utf-8"))
        if emptied.encode("utf-8") == fleet_bytes:
            failures.append(
                "the fleet hook shim has no prefilter to empty, so that phase could not run"
            )
        else:
            with open(paths.fleet_shim, "wb") as fh:
                fh.write(emptied.encode("utf-8"))
            try:
                _fails, checks = run_verify(
                    "with the fleet hook prefilter emptied, expect FAIL on muse", ("FAIL",)
                )
                for key in ("muse",):
                    if not any(
                        c.target == key and c.name.startswith("deny/") and c.status == "FAIL"
                        for c in checks
                    ):
                        failures.append(
                            f"verify did NOT fail {key} with the fleet hook prefilter emptied: a shim that allows "
                            "everything would read as healthy"
                        )
            finally:
                with open(paths.fleet_shim, "wb") as fh:
                    fh.write(fleet_bytes)

        # MiniMax owns its shim and adapter.  Damage those paths independently:
        # changing Muse's shared fleet shim must not be treated as MM coverage.
        def require_minimax_damage(checks: list[Check], damage: str) -> None:
            for name in (
                "deny/login-PATH",
                "Read/probe-placeholder/deny/hook-env",
                "Write/probe-placeholder/deny/hook-env",
            ):
                if not any(
                    c.target == "minimax" and c.name == name and c.status == "FAIL" for c in checks
                ):
                    failures.append(f"verify did NOT fail minimax {name} {damage}")
            if not any(c.target == "tools" and c.status == "FAIL" for c in checks):
                failures.append(f"verify tools did not notice MiniMax damage {damage}")

        mm_shim = os.path.join(paths.stable, MINIMAX_HOOK_NAME)
        mm_bytes = _read_bytes(mm_shim)
        with open(mm_shim, "wb") as fh:
            fh.write(b"#!/bin/sh\nexit 0\n")
        try:
            _fails, checks = run_verify(
                "with the MiniMax hook shim allowing everything, expect FAIL on minimax", ("FAIL",)
            )
            require_minimax_damage(checks, "with an allow-everything MiniMax hook")
        finally:
            with open(mm_shim, "wb") as fh:
                fh.write(mm_bytes)
        mm_adapter = os.path.join(paths.package_dir, "minimax_guard_hook.py")
        os.rename(mm_adapter, mm_adapter + ".disabled")
        try:
            _fails, checks = run_verify(
                "with the MiniMax adapter renamed, expect FAIL on minimax", ("FAIL",)
            )
            require_minimax_damage(checks, "with the MiniMax adapter missing")
        finally:
            os.rename(mm_adapter + ".disabled", mm_adapter)
        secret = os.path.join(paths.package_dir, SECRET_GUARD_MODULE)
        os.rename(secret, secret + ".disabled")
        try:
            _fails, checks = run_verify(
                "with the secret guard module renamed, expect FAIL on muse and minimax", ("FAIL",)
            )
            for key in ("muse", "minimax"):
                if not any(
                    c.target == key and c.name.startswith("secret/") and c.status == "FAIL"
                    for c in checks
                ):
                    failures.append(
                        f"verify did NOT fail {key} with the secret guard missing: the fleet hook would be the lane guard alone"
                    )
        finally:
            os.rename(secret + ".disabled", secret)
        fails, _ = run_verify("after the third repair, expect no FAIL", ("FAIL",))
        if fails:
            failures.append(f"verify reported {fails} FAIL after the fleet hook was restored")
    if failures:
        for f in failures:
            emit(f"self-test FAIL: {f}")
        return EXIT_FAIL
    emit(
        "self-test PASS: the install verifies, a renamed guard module, an emptied prefilter, an allow-everything fleet hook, "
        "a foreign git at the shim link, independent MiniMax shim/adapter damage and a missing secret guard each make verify "
        "FAIL, and each repair verifies again"
    )
    return EXIT_OK


# --------------------------------------------------------------------------- entry point


def main(argv: Sequence[str] | None = None, stdout=None, stderr=None) -> int:
    out = sys.stdout if stdout is None else stdout

    def emit(line: str) -> None:
        out.write(line + "\n")
        out.flush()

    old_stderr = sys.stderr
    if stderr is not None:
        sys.stderr = stderr
    try:
        parser = _build_parser()
        try:
            args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
        except SystemExit as exc:
            return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE
        try:
            if args.self_test:
                return self_test(emit, timeout=args.timeout, minimal_path=not args.no_minimal_path)
            if not args.cmd:
                parser.print_usage(sys.stderr)
                return EXIT_USAGE
            handler = {"plan": _cmd_plan, "apply": _cmd_apply, "verify": _cmd_verify}[args.cmd]
            return handler(args, emit)
        except SystemExit as exc:
            return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE
        except Refused as exc:
            emit(f"REFUSED {exc}")
            return EXIT_FAIL
    finally:
        sys.stderr = old_stderr


if __name__ == "__main__":
    sys.exit(main())
