#!/usr/bin/env python3
"""fleet-ops-control:  start, stop, restart and update the fleet's own processes, and nothing else.

  python3 scripts/fleet-ops-control.py mac start|stop|restart LABEL       (--plan | --yes) [--json]
  python3 scripts/fleet-ops-control.py pm2 start|stop|restart NAME        (--plan | --yes) [--json]
  python3 scripts/fleet-ops-control.py server start|stop|restart UNIT     (--plan | --yes) [--json]
  python3 scripts/fleet-ops-control.py server logs UNIT                   (--plan | --yes) [--json]
  python3 scripts/fleet-ops-control.py server update NAME                 (--plan | --yes) [--json]
  python3 scripts/fleet-ops-control.py server update-status fleet-cli.ID.BASELINE --plan [--json]
  python3 scripts/fleet-ops-control.py server unit-status UNIT            --plan [--json]
  python3 scripts/fleet-ops-control.py server redeploy RESOURCE_UUID      (--plan | --yes) [--json]
  python3 scripts/fleet-ops-control.py server eavesdropper-status server --plan [--json]
  python3 scripts/fleet-ops-control.py server eavesdropper-settings server    (--plan | --yes) [--json]
  python3 scripts/fleet-ops-control.py eavesdropper-settings get|plan|apply [--set KEY=VALUE ...]
  python3 scripts/fleet-ops-control.py --receive-operator-settings-bootstrap  (local stdin handoff only)
                                       [--remove KEY.SUBKEY ...] [--file PATH]
                                       [--expect SHA256] [--yes] [--json]
  python3 scripts/fleet-ops-control.py server operator-sessions server --plan [--json]
  python3 scripts/fleet-ops-control.py server operator-wakes server    --plan [--json]
  python3 scripts/fleet-ops-control.py server router-health server     --plan [--json]
  python3 scripts/fleet-ops-control.py server test-wake SEAT.LETTER.GEN.HOST (--plan | --yes) [--json]
  python3 scripts/fleet-ops-control.py server pause|pause-wakes|resume server|SEAT (--plan | --yes) [--json]
  python3 scripts/fleet-ops-control.py --from-ssh                        (the forced command)
  python3 scripts/fleet-ops-control.py --from-muster                      (the forced command of muster-exec)
  python3 scripts/fleet-ops-control.py --check-token                      (install check, not over ssh)

`scripts/fleet-ops-control.json` is the one allowlist.  A label, a unit or an update that is
not in it cannot be touched, and the allowlist is read and checked again on every run and on
every path, the ssh one included.

What it promises:

  * `--plan` prints the commands it would run and changes nothing.  `--yes` runs them.  With
    neither it refuses.
  * Every command is an argv list run without a shell.  Labels and unit names must match a
    strict pattern before they reach an argv, and their output is kept private.  Update
    stderr is bounded and classified into fixed error codes, never returned verbatim.
    `server logs` is the deliberate exception: a `--yes` run returns
    the last 200 journal lines (at most 64 KiB, with a truncation note when cut) in the
    answer's `output`, while a `--plan` carries no log text at all.  The journal it reads is the
    entry's `logsUnit`, which is the unit itself unless the entry names another, and for a timer
    is the service the timer starts (`x.timer` reads `x.service`), because a timer's own journal
    holds only Started and Stopped.  Mac LaunchAgents have
    no log verb, because launchd has no uniform log file to tail.  `pm2` verbs act on the
    Mac pm2 applications the allowlist names, with one `pm2 start|stop|restart NAME` argv
    and no ecosystem fallback.  A `start` first reads `pm2 jlist`:  a stale record (online
    with no process behind it) is planned as a restart, because pm2 answers a start on one
    with "already started" and starts nothing, and an application pm2 no longer remembers
    is refused at plan time rather than recreated from the ecosystem file.
  * `redeploy` takes a uuid only when the latest `server-status.json` lists it as a Coolify
    resource, so no uuid or host is kept in this repo.  The Coolify token is read through
    the shared Infisical client with this service's own scoped token, into memory, sent in
    one request header and never printed, logged or passed in an argv.  A forced command
    has only the environment sshd gives it, so the token comes from `ops-control.env`
    (0600).
    `--check-token` reads the token the same way and asks Coolify whether it accepts
    that token for a deploy, naming a uuid that can match no resource, so it proves the
    whole path and deploys nothing.
  * `--from-ssh` is the forced command of the `fleet-ops-ctl` key.  It reads
    `SSH_ORIGINAL_COMMAND`, refuses any shell metacharacter, splits it with `shlex`, and
    accepts only a `server` verb, one target, one of `--plan` or `--yes` and an optional
    `--json`.  Anything more is refused.
  * `server eavesdropper-status server --plan` reads the server eavesdropper's `status.json`
    with `docker exec --user simpletools eavesdropper /bin/cat /data/listener/status.json` (docker
    group membership, no sudo, run as the container's own unprivileged account, a pinned
    environment with an empty private docker config, at most 1 MiB, 15 seconds) and answers it
    reduced to names, counts, tokens and times by `scripts/reduced_status.py`.  It
    takes no lock, writes no audit row for a plan and refuses `--yes`.  When the status cannot be
    read the result is `unavailable` with an `errorCode` word (never a path or docker's own
    text) and the exit status is 1, although no command failed.
  * `eavesdropper-settings` changes allowlisted settings of the Eavesdropper's live config
    (`/data/listener.toml` in the `eavesdropper` container) and nothing else.  The work is
    `scripts/simple_tools/server/eavesdropper_settings_edit.py`, and `scripts/fleet-ops-eavesdropper-settings.json`
    is its one allowlist, read from beside this helper with the same owner and mode rule as the
    reducer module.  `get` answers the allowlisted settings (never the file), `plan` the settings
    and lines that would change with the Eavesdropper's own check-config verdict, and `apply` backs
    up, writes atomically, reloads and reads back, putting the old file back when the Eavesdropper
    refuses.  `apply` is refused (`apply_disabled`) until the allowlist says `"applyEnabled": true`,
    which is the owner's switch.  With `--file PATH` the editor runs in this process on that file
    (a copy, a fixture);  without it, on the server only, it runs inside the container with one
    fixed `docker exec -i --user simpletools eavesdropper` argv and the request on its standard
    input, so no word of a request reaches an argv.  Over ssh the verb is
    `server eavesdropper-settings server` with `--plan` (a get, or a plan when standard input holds
    `{"set": {...}}`) or `--yes` (the apply, which must carry the plan's hash as
    `expectPlanSHA256`, or is refused with `plan_hash_required`, or `plan_hash_invalid` when the
    hash is not 64 lowercase hex characters);  `--file` and `--set` are not offered there.  A get is "standard input
    ended with nothing on it", so the caller must close it (the `-n` option of ssh, or `</dev/null`):  a
    plain `ssh` from a terminal keeps it open, and the request is then refused (`usage`) after
    the bounded read's five seconds.  A table such as a
    seat's `budget` is set whole, and a value that would drop a sub-key the file has is refused
    unless the request names it (`--remove`, or `remove` on standard input).  An apply holds the one
    action lock and writes one audit row with the target `eavesdropper settings` and no setting or
    value.  The `--from-muster` route does not offer it.
  * `server operator-sessions server --plan` and `server operator-wakes server --plan` read the
    server Operator's session registry and its wake records, each with one fixed `docker exec
    --user simpletools eavesdropper /usr/local/bin/python3 -I -c PROGRAM PLACE...`, where PROGRAM
    and every PLACE are constants of this file (no shell, no sudo, no word from the request, the
    same pinned docker environment, at most 1 MiB, 20 seconds, and the program stops itself
    after 15, so a slow read is not left running in the container).  The program opens the registry
    read-only and reads the listener's records through the container's own read-only views, and
    prints only the columns named here;  this helper then checks every value against a fixed
    shape and drops what does not fit.  The sessions answer holds letters, seats, platforms,
    hosts, states, times and Linear issue ids;  the wakes answer holds counts, wake ids, Zulip
    message ids, state and reason codes and times.  Neither holds a title, a message body, a
    topic or channel name, a sender, a link, a native session id, a record id or a path.  Like
    `eavesdropper-status` they take no lock, write no audit row for a plan, refuse `--yes` and
    any target but `server`, need no allowlist entry, and answer `unavailable` with an
    `errorCode` word and exit status 1 when the store cannot be read.  The `--from-muster`
    route does not offer them.
  * `server router-health server --plan` reads the one wake router's `GET /health` on loopback
    8794 (ignoring proxies and refusing redirects) and reduces each seat to installed or not,
    delivery on or off, registry configured or not, counts and fixed reason words only (never a
    URL, key or free text).  Like `eavesdropper-status` it takes no lock, writes no audit row for a
    plan, refuses `--yes` and any target but `server`, needs no allowlist entry, and answers
    `unavailable` with an `errorCode` word and exit status 1 when the router cannot be reached or
    answers unexpectedly.  The `--from-muster` route does not offer it.
  * `server test-wake SEAT.LETTER.GEN.HOST` (`CLAUDE.BB.2.S`) sends the seat's wake router one
    dry-run wake (`"test": true`) addressed to that one chat of the letter registry, with the
    Eavesdropper's own `simple-chat daemon test-wake --seat SEAT --letter LETTER --json`, run with one
    fixed `docker exec --user simpletools eavesdropper /app/scripts/simple_tools/server/entrypoint.sh`
    argv (the entrypoint loads the routine's variables from Infisical;  no shell, no sudo, the pinned
    docker environment, at most 256 KiB, 90 seconds).  Before anything is sent, the registry is read
    (the `operator-sessions` program) and the target must be exactly one live chat with that seat,
    letter, generation and host:  `target_gone`, `target_ambiguous` and `registry_unavailable` refuse
    it, at plan time and again under the lock just before the run.  The router picks as it would for
    a real wake, delivers nothing and logs one test receipt;  a pick of any other chat is a failed
    test (`letter_not_picked`, `wrong_target`), never a fallback.  `--plan` shows the one command and
    runs nothing;  `--yes` holds the one action lock, writes one audit row naming the chat, and answers
    `testWake`:  the target, the wake id, whether the router accepted the dry run, `delivered` false,
    and the router's health and pick as booleans, counts, letters and code words only (never the
    request body, a topic, a session id, a link, a routine's host or its variable names).  A dry run
    that picked the addressed chat is `done`;  any other is `failed` with the reason word as
    `errorCode`.  The `--from-muster` route does not offer it.
  * `server pause TARGET`, `server pause-wakes TARGET` and `server resume TARGET` (AFC-832) run the
    Eavesdropper's own kill switch, `simple-chat daemon pause [--seat SEAT] [--wakes-only]` or
    `simple-chat daemon resume [--seat SEAT]`, with the same fixed entrypoint argv and bound as
    test-wake (90 seconds, at most 16 KiB), then a read-back of up to 30 seconds.  TARGET is `server`
    (every seat) or one seat the Eavesdropper's status lists (`seat_unknown` otherwise,
    `status_unavailable` when the status cannot be read).  `pause` stops wakes and live interrupts,
    `pause-wakes` wakes only, and capture goes on under both;  `resume server` lifts every pause and
    `resume SEAT` that seat's own.  Refused before anything runs:  a resume with nothing to lift
    (`not_paused`), a pause file the status shows in another shape (`pause_unreadable`), any change
    while a drain window is in force (`drain_active`), and a wakes-only pause over a full one
    (`would_loosen`).  Nothing here pauses on its own:  each run is a previewed, deliberate gesture.
    `--plan` shows the one command and the pause in force (`pause`:  the fleet-wide entry and each
    seat's, as booleans, a word for who set it and when) and runs nothing;  `--yes` runs every check
    again under the one action lock, runs the command, and reads the result back from the status,
    never from what the command printed:  `done` when the status shows the change, and `unknown`
    when it may still land (`not_confirmed`, `timeout`, `too_large`, `pause_unreadable`,
    `pause_failed`).  One audit row names the verb and the target, refusals included.  The
    `--from-muster` route does not offer them.
  * `server unit-status UNIT --plan` reads one listed unit (an entry of the allowlist's server `units`
    or its `watch` list, in the scope the entry names) with one fixed `systemctl [--user] show`, no
    sudo, and answers its ActiveState, SubState, Result, last exit time and (for a timer) last
    trigger and next elapse as bounded tokens and ISO-8601 UTC times, with the helper's own
    clock as `checkedAt`.  It takes no
    lock, writes no audit row for a plan and refuses `--yes` (audited, like every refused `--yes`).  A
    unit that systemctl cannot show, or shows in a way this reader does not accept, is refused with
    an `errorCode`, never with systemd's own text.  The `--from-muster` route does not offer it.
  * Every `--yes` run appends one JSON line to `~/.local/state/fleet-tools/ops-audit.jsonl`
    (0600): time, host role, verb, target and result.  No command output is recorded, and a
    redeploy is recorded by its resource name, never its uuid.  Each row also has a short
    `id`, and the `--yes` answer carries it (`auditID`) with the row's target (`auditTarget`),
    so the caller's own log can name the row this run wrote.
  * One `--yes` runs at a time on a machine:  a second one while another holds
    `~/.local/state/fleet-tools/ops-control.lock` is refused with `errorCode` `action_busy`.
    Plans, update-status reads and journal reads take no lock.  A chain of commands that
    stops at a failure says how many finished first (`completedCommands`).

An update is submitted until a new successful service invocation is observed; API acceptance
of a redeploy is also submitted.  Neither is called completed from submission alone.

`--from-muster` is the forced command of the `muster-exec` key (`server-route-spec.md`, version 5).
`SSH_ORIGINAL_COMMAND` holds four words (`server VERB TARGET --plan|--yes`) and standard input one
JSON document.  A plan or a read needs no approval and is rate limited; a run needs an approval
signed by an enrolled device's approval key, inside a two-minute window, with a fresh nonce recorded
before anything runs, and only if the plan this helper builds hashes to the approved hash.  Every
answer is signed with the helper's own key.  All of that is `muster_approval.py`, a sibling file
loaded by its fixed place, never through `sys.path`, and only when it is owned as the installed
layout requires.  This branch reads one environment variable, `SSH_ORIGINAL_COMMAND`, first, and then empties
the environment (leaving a fixed HOME and PATH) before the approval module and `cryptography` are
loaded: its paths come from constants and the account database.  `muster trust-list chain --yes` is
the one request that stores the trust list, so the route stays inert (every approval is
`no_trust_list`) until a chain has been accepted.

Exit status: 0 planned, submitted or done, 1 a command failed (or, for `server
eavesdropper-status`, `server operator-sessions`, `server operator-wakes` and
`server router-health` alone, the store or router could not be read: result `unavailable`, with no
command failed), 2 refused.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import fcntl
import hashlib
import hmac
import importlib.util
import json
import os
import re
import secrets
import selectors
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import time
import types
import urllib.error
import urllib.parse
import uuid
from pathlib import Path

TOOL = "fleet-ops-control"
SCHEMA_VERSION = 1
CONFIG_PATH = Path(__file__).resolve().parent / "fleet-ops-control.json"
CONFIG_MAX_BYTES = 64 * 1024
STATUS_MAX_BYTES = 8 * 1024 * 1024
# The collector runs every 15 minutes; Muster calls a report older than 45 minutes stale,
# and a redeploy must not trust one either.
STATUS_MAX_AGE_SECONDS = 45 * 60
SSH_COMMAND_MAX = 256

ACTIONS = ("start", "stop", "restart")
VM_ACTIONS = ("vm-start", "vm-stop", "vm-restart")
SCOPES = ("system", "user")
# Every pattern below is used with `fullmatch`, never `match`, because `$` would also
# accept a trailing newline.
# A launchd label: reverse-DNS letters, digits, dots, dashes and underscores.
LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,126}")
# A systemd unit this tool may name: a plain service or timer, no template or path escapes.
UNIT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,120}\.(service|timer)")
UPDATE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
VM_TARGET_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
VM_CONTAINER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
VM_AUDIT_TARGET = "botfleet-vm"
BOTFLEET_VM_TIMEOUT = 60
BOTFLEET_VM_ENDPOINTS = {
    "vm-start": "/api/system/control/vms/start",
    "vm-stop": "/api/system/control/vms/stop",
    "vm-restart": "/api/system/control/vms/restart",
}
# A pm2 application name: the registry's own lowercase shape, never a flag or a path.
PM2_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
LOG_MAX_LINES = 200
LOG_MAX_BYTES = 64 * 1024
LOG_TRUNCATED_NOTE = "[fleet-ops-control: output truncated to the last 200 lines / 64 KiB]"
# Coolify resource uuids are short lowercase letters and digits.
UUID_RE = re.compile(r"[A-Za-z0-9]{6,64}")
# What may appear in SSH_ORIGINAL_COMMAND at all: no quote, no shell metacharacter.
SSH_SAFE_RE = re.compile(r"[A-Za-z0-9 ._@-]{1,%d}" % SSH_COMMAND_MAX)
# Only an application: the collector reads its uuid from the `coolify.applicationUuid`
# label.  A service or a database carries no such label, so its row holds a resource
# name in `uuid`, and a name must never reach Coolify as a uuid.
REDEPLOYABLE_TYPES = ("application",)

LAUNCHCTL = "/bin/launchctl"
SYSTEMCTL_CANDIDATES = ("/usr/bin/systemctl", "/bin/systemctl")
JOURNALCTL_CANDIDATES = ("/usr/bin/journalctl", "/bin/journalctl")
DOCKER_CANDIDATES = ("/usr/bin/docker", "/bin/docker")
# `server eavesdropper-status` reads the status document of the server's eavesdropper (the
# listener daemon) out of its container with one fixed argv, `docker exec --user simpletools
# eavesdropper /bin/cat /data/listener/status.json`: no shell, no sudo, no flag or path from the
# request.  The caller's account needs only membership of the `docker` group, and the read runs
# as the container's own unprivileged account (the file is 0600 and that account's), never as
# root.  /data is the daemon's SIMPLE_TOOLS_STATE_DIR, a docker volume, and the listener's own
# `listener_dir` puts status.json at <state dir>/listener/status.json.
EAVESDROPPER_TARGET = "server"
EAVESDROPPER_CONTAINER = "eavesdropper"
EAVESDROPPER_USER = "simpletools"
EAVESDROPPER_CAT = "/bin/cat"
EAVESDROPPER_STATUS_PATH = "/data/listener/status.json"
EAVESDROPPER_STATUS_MAX_BYTES = 1024 * 1024
EAVESDROPPER_READ_TIMEOUT = 15
# The whole environment of that docker call is built here, never taken from the caller's: a fixed
# PATH, the local socket, and an empty private directory as both DOCKER_CONFIG and HOME, so no
# docker config, context, credential helper or proxy setting of the account can apply.
DOCKER_PATH = "/usr/bin:/bin"
DOCKER_HOST = "unix:///var/run/docker.sock"
# Only the start of docker's stderr is kept, to be compared with known phrases and never repeated.
DOCKER_STDERR_MAX = 4096
# Docker's own words for a container that cannot be exec'd into (compared ignoring case).
DOCKER_NOT_RUNNING_PHRASES = ("is not running", "no such container", "is restarting")
# How long to wait for a child to be reaped after it was killed, so a child that will not die
# cannot hold this helper forever.
KILL_WAIT_SECONDS = 5
# The reducer module sits beside the helper, in the helper's own folder: `scripts/` in a source
# checkout, and on the server ~/.local/lib/fleet-resource-control of the account that runs the
# helper (jay), which scripts/hetzner/install-resource-control.sh installs as that account's own
# code.  It is opened without following a symlink and judged by fstat on the open descriptor,
# never by a path check.  The layout is read from who owns that folder.  A folder owned by
# TRUSTED_MODULE_UID (root) is the earlier root-owned layout: the file must be root's too, and
# neither may be writable by group or others.  Any other folder must be the calling account's own
# (the server install and a checkout alike):  the file may be that account's or root's, and still
# no group or other write bit is allowed.  A folder owned by another account is refused.  Nothing
# in the request or the environment selects a place.
HELPER_DIR = Path(__file__).resolve().parent
TRUSTED_MODULE_UID = 0
REDUCED_STATUS_NAME = "reduced_status.py"
REDUCED_STATUS_MAX_BYTES = 256 * 1024
# The reason words an unavailable answer may carry, each with the plain sentence for `detail`.
# `eavesdropper-settings`:  the editor module and its allowlist sit beside this helper;  inside the
# container the module is at its image path.  Every word of the docker argv is a constant here.
EAVESDROPPER_SETTINGS_VERB = "eavesdropper-settings"
EAVESDROPPER_SETTINGS_TARGET = "server"
# The server-route action set; direct CLI choices remain get/plan/apply.
EAVESDROPPER_SETTINGS_ACTIONS = ("get", "plan", "apply", "save", "initialize", "reconcile")
EAVESDROPPER_SETTINGS_ALLOWLIST_NAME = "fleet-ops-eavesdropper-settings.json"
EAVESDROPPER_SETTINGS_ALLOWLIST_MAX_BYTES = 64 * 1024
EAVESDROPPER_SETTINGS_EDITOR_PARTS = ("simple_tools", "server", "eavesdropper_settings_edit.py")
EAVESDROPPER_SETTINGS_EDITOR_MAX_BYTES = 256 * 1024
EAVESDROPPER_SETTINGS_EDITOR_PYTHON = "/usr/local/bin/python3"
EAVESDROPPER_SETTINGS_EDITOR_PATH = "/app/scripts/simple_tools/server/eavesdropper_settings_edit.py"
EAVESDROPPER_SETTINGS_REQUEST_MAX_BYTES = 32 * 1024
EAVESDROPPER_SETTINGS_ANSWER_MAX_BYTES = 512 * 1024
EAVESDROPPER_SETTINGS_EDIT_TIMEOUT = 180
EAVESDROPPER_SETTINGS_STDIN_TIMEOUT = 5
EAVESDROPPER_SETTINGS_AUDIT_TARGET = "eavesdropper settings"
SETTINGS_RECEIVE = "--receive-operator-settings-bootstrap"
SETTINGS_PROJECT = "INFISICAL_OPERATOR_SETTINGS_PROJECT_ID"
SETTINGS_WRITER = "OPERATOR_SETTINGS_INFISICAL_WRITE_TOKEN"
SETTINGS_STORE = "operator-settings.env"
SETTINGS_IMAGE = "operator-settings-image.json"
SETTINGS_BOOTSTRAP_MAX = 64 * 1024
SETTINGS_BOOTSTRAP_DEPTH = 16
SETTINGS_BOOTSTRAP_NODES = 1000
SETTINGS_IMAGE_RE = re.compile(r"sha256:[0-9a-f]{64}")
SETTINGS_CID_RE = re.compile(r"[0-9a-f]{64}")
EAVESDROPPER_SETTINGS_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,47}")
# The shape of a plan's `planSHA256`, which the server `--yes` form must carry as `expectPlanSHA256`.
EAVESDROPPER_SETTINGS_PLAN_SHA256_RE = re.compile(r"[0-9a-f]{64}")
EAVESDROPPER_SETTINGS_RESULTS = (
    "read",
    "planned",
    "unchanged",
    "applied",
    "saved",
    "initialized",
    "refused",
    "failed",
)

EAVESDROPPER_UNAVAILABLE = {
    "docker_unavailable": "docker could not be run",
    "timeout": "reading the status took too long",
    "container_not_running": "the eavesdropper container is not running",
    "read_failed": "the eavesdropper container or its status file could not be read",
    "too_large": "the status file is larger than the allowed size",
    "not_json": "the status file is not a JSON object",
    "module_unavailable": "the status reduction module is not installed beside the helper",
}
# `server operator-sessions` and `server operator-wakes` read the server Operator's own stores
# out of the same container.  The registry is a SQLite database and the wake records are a
# folder per seat, so neither can be read with `cat`:  each verb runs one constant Python
# program inside the container, as the container's own unprivileged account, with `-I` (no
# environment variable, no user site folder and no current folder reaches the interpreter).
# The program and the places it is given are constants of this file;  no word of a request
# reaches the argv.  The interpreter is named in full, so no PATH inside the container is used.
OPERATOR_TARGET = "server"
OPERATOR_PYTHON = "/usr/local/bin/python3"
OPERATOR_REGISTRY_PATH = "/data/operator/registry.sqlite3"
# The daemon's state root (its SIMPLE_TOOLS_STATE_DIR):  one folder per seat sits directly under
# it (`<SEAT>/wakes.jsonl` and the rest), beside `listener/`, `logs/` and `operator/`.
OPERATOR_STATE_ROOT = "/data"
OPERATOR_SCRIPTS_DIR = "/app/scripts"
OPERATOR_READ_MAX_BYTES = 1024 * 1024
OPERATOR_READ_TIMEOUT = 20
# Each program stops itself after this long and answers `timeout`.  It is shorter than the read's
# own limit on purpose:  when that limit kills the local `docker exec`, the process it started
# inside the container is not killed with it, so a slow read would otherwise run on beside the
# daemon after its answer was given up.  The stop does not depend on the answer being written:
# with nobody left to read it, the program still exits.
OPERATOR_PROGRAM_SECONDS = 15
OPERATOR_SCHEMA = 1
# The caps the programs apply inside the container and the reducers apply again here.
OPERATOR_MAX_SESSIONS = 300
OPERATOR_MAX_ISSUES = 8
OPERATOR_MAX_SEATS = 64
OPERATOR_MAX_ROWS = 10
OPERATOR_MAX_KEYS = 32
OPERATOR_MAX_MESSAGE_IDS = 16
OPERATOR_WAKE_WINDOW_HOURS = 24
OPERATOR_COUNT_MAX = 1_000_000_000
# The sessions program:  argv[1] is the registry file.  It opens the database read-only and
# selects the columns the answer needs and no others.  The native session id, the links and the
# profile scope are never selected;  the title and the project come along so the Operator panel
# can filter chats by repo and search by title, at the owner's ask.  The record id is used for the
# join inside the query and is never printed.  A registry from before the issues table has no
# issues, and that is decided by asking the database whether the table is there, never by a
# failed query, so a locked database is not answered as sessions without issues.  Anything that
# goes wrong is one fixed word:  `store_busy` when a writer held the lock past the five-second
# wait, and `store_recovering` when a writer died mid-write and left a journal that a read-only
# handle may not roll back (the next read-write open of the registry, which the Operator itself
# makes, clears it).  The handle stays `mode=ro`:  a read-write handle would recover that journal,
# and it would also give this route write access to the registry.
OPERATOR_SESSIONS_PROGRAM = r"""
import json
import os
import sqlite3
import sys
import threading
import urllib.parse

LIMIT = __LIMIT__
SECONDS = __SECONDS__
COLUMNS = (
    "s.seat, s.platform, s.verified_host, s.state, s.wake_capability, s.registered_at,"
    " s.last_seen_at, a.letter, a.generation, s.title, s.project"
)
JOIN = (
    " FROM sessions s LEFT JOIN alias_assignments a"
    " ON a.record_id = s.record_id AND a.retired_at IS NULL"
)
TAIL = " WHERE s.state = 'active' ORDER BY s.last_seen_at DESC, s.record_id LIMIT ?"


def read(path):
    if not os.path.isfile(path):
        return {"error": "store_missing"}
    conn = sqlite3.connect("file:" + urllib.parse.quote(path) + "?mode=ro", uri=True, timeout=5)
    try:
        counts = [list(row) for row in conn.execute("SELECT state, COUNT(*) FROM sessions GROUP BY state")]
        issues = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'session_issues'"
        ).fetchone()
        if issues:
            rows = conn.execute(
                "SELECT " + COLUMNS + ", i.issues" + JOIN
                + " LEFT JOIN session_issues i ON i.record_id = s.record_id" + TAIL,
                (LIMIT,),
            ).fetchall()
        else:
            rows = [
                tuple(row) + (None,)
                for row in conn.execute("SELECT " + COLUMNS + JOIN + TAIL, (LIMIT,))
            ]
    finally:
        conn.close()
    return {"counts": counts, "rows": [list(row) for row in rows]}


def word(error):
    name = getattr(error, "sqlite_errorname", None) or ""
    if name in ("SQLITE_READONLY_ROLLBACK", "SQLITE_READONLY_RECOVERY"):
        return "store_recovering"
    if name.startswith(("SQLITE_BUSY", "SQLITE_LOCKED")):
        return "store_busy"
    return "reader_failed"


def late():
    if once.acquire(False):
        try:
            os.write(1, b'{"error": "timeout"}')
        finally:
            os._exit(0)


once = threading.Lock()
timer = threading.Timer(SECONDS, late)
timer.daemon = True
timer.start()
try:
    answer = read(sys.argv[1])
except sqlite3.Error as error:
    answer = {"error": word(error)}
except Exception:
    answer = {"error": "reader_failed"}
once.acquire()
sys.stdout.write(json.dumps(answer))
""".replace("__LIMIT__", str(OPERATOR_MAX_SESSIONS)).replace(
    "__SECONDS__", str(OPERATOR_PROGRAM_SECONDS)
)
# The wakes program:  argv[1] is the daemon's state root (one folder per seat, named in capitals,
# so `listener`, `logs` and `operator` are never taken for one) and argv[2] the folder that holds the container's own `simple_tools` package, whose read-only views
# (`listener_records`, the ones the listener's signed read API answers with) do the reading, so
# the file formats stay the daemon's.  Those views carry Zulip-authored text;  this program
# copies out only counts, ids, state and reason words and times, so no body, title, topic,
# channel, sender or link is ever printed.  A seat whose records cannot be read is named and
# skipped, and a root with no seat folder at all is `store_missing`, never a count of zero.
OPERATOR_WAKES_PROGRAM = (
    r"""
import json
import os
import re
import sys
import threading

ROOT, SCRIPTS = sys.argv[1], sys.argv[2]
SEATS, ROWS, HOURS, SECONDS = __SEATS__, __ROWS__, __HOURS__, __SECONDS__
SEAT_RE = re.compile(r"[A-Z0-9][A-Z0-9_-]{0,31}")


def read():
    if not os.path.isdir(ROOT):
        return {"error": "store_missing"}
    sys.path.insert(0, SCRIPTS)
    from simple_tools import listener_records as records

    names = sorted(
        name
        for name in os.listdir(ROOT)
        if SEAT_RE.fullmatch(name) and os.path.isdir(os.path.join(ROOT, name))
    )
    if not names:
        return {"error": "store_missing"}
    answer = {"seat_count": len(names), "seats": [], "unreadable": []}
    for seat in names[:SEATS]:
        try:
            wakes = records.wakes_view(ROOT, seat, since_hours=HOURS, limit=ROWS)
            held = records.held_back_view(ROOT, seat, limit=ROWS)
            owner = records.owner_queue_view(ROOT, seat, limit=ROWS)
            answer["seats"].append(
                {
                    "seat": seat,
                    "recent": {
                        "total": wakes.get("total"),
                        "by_state": wakes.get("by_state"),
                        "rows": [
                            {
                                key: item.get(key)
                                for key in (
                                    "wake_id", "state", "ts", "dm", "owner", "catch_up",
                                    "reason", "trigger_ids",
                                )
                            }
                            for item in wakes.get("items") or []
                        ],
                    },
                    "held_back": {
                        "count": held.get("count"),
                        "lost": held.get("lost"),
                        "reasons": held.get("reasons"),
                        "rows": [
                            {key: item.get(key) for key in ("message_id", "at", "reason", "dm")}
                            for item in held.get("items") or []
                        ],
                    },
                    "owner_queue": {
                        "pending": owner.get("pending"),
                        "rows": [
                            {key: item.get(key) for key in ("seq", "ts", "kind", "risk")}
                            for item in owner.get("items") or []
                        ],
                    },
                }
            )
        except Exception:
            answer["unreadable"].append(seat)
    return answer


def late():
    if once.acquire(False):
        try:
            os.write(1, b'{"error": "timeout"}')
        finally:
            os._exit(0)


once = threading.Lock()
timer = threading.Timer(SECONDS, late)
timer.daemon = True
timer.start()
try:
    answer = read()
except Exception:
    answer = {"error": "reader_failed"}
once.acquire()
sys.stdout.write(json.dumps(answer))
""".replace("__SEATS__", str(OPERATOR_MAX_SEATS))
    .replace("__ROWS__", str(OPERATOR_MAX_ROWS))
    .replace("__HOURS__", str(OPERATOR_WAKE_WINDOW_HOURS))
    .replace("__SECONDS__", str(OPERATOR_PROGRAM_SECONDS))
)
# verb -> (the program, the constant places it is given, the key of the answer, the detail).
OPERATOR_READS = {
    "operator-sessions": (
        OPERATOR_SESSIONS_PROGRAM,
        (OPERATOR_REGISTRY_PATH,),
        "sessions",
        "read-only list of the server Operator's live sessions",
    ),
    "operator-wakes": (
        OPERATOR_WAKES_PROGRAM,
        (OPERATOR_STATE_ROOT, OPERATOR_SCRIPTS_DIR),
        "wakes",
        "read-only summary of the server Operator's wakes",
    ),
}
# The reason words an unavailable answer of those two verbs may carry.
OPERATOR_UNAVAILABLE = {
    "docker_unavailable": "docker could not be run",
    "timeout": "reading the Operator's store took too long",
    "container_not_running": "the eavesdropper container is not running",
    "read_failed": "the eavesdropper container could not be read",
    "too_large": "the answer is larger than the allowed size",
    "not_json": "the answer is not a JSON object",
    "store_missing": "the Operator's store is not in the container",
    "store_busy": "the Operator's store was locked by a writer",
    "store_recovering": "the Operator's store is waiting for a writer to recover it",
    "reader_failed": "the Operator's store could not be read",
}
# The words a program may answer for itself;  any other word it prints is `reader_failed`.
OPERATOR_PROGRAM_WORDS = ("store_missing", "store_busy", "store_recovering", "timeout")
# The shapes a value must have to reach an answer of those two verbs (always `fullmatch`).  A
# value that does not fit is dropped to null or its row is left out;  it is never repaired.
OPERATOR_SEAT_RE = re.compile(r"[A-Z0-9][A-Z0-9_-]{0,31}")
OPERATOR_PLATFORM_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
OPERATOR_LETTER_RE = re.compile(r"[A-Z]{1,2}")
OPERATOR_ISSUE_RE = re.compile(r"[A-Z][A-Z0-9]{0,7}-[0-9]{1,7}")
OPERATOR_WORD_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
OPERATOR_WAKE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")
OPERATOR_ISO_RE = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.[0-9]{1,6})?(?:Z|\+00:00)"
)
OPERATOR_HOSTS = {"mac": "M", "server": "S", "cloud": "C", "aws": "A"}
OPERATOR_SESSION_STATES = ("active", "closed")
OPERATOR_WAKE_CAPABILITIES = ("code-supported", "none", "unknown")
# The ledger states of a wake that never went to an adapter:  only then is the row's `reason` a
# fixed code.  A failed wake's reason is free text and is never read.
OPERATOR_STOP_STATES = ("skipped", "dropped", "held_back", "surfaced", "expired", "evicted")
# Seconds since 1970 that can be a time the daemon wrote:  2000 to 2100.
OPERATOR_EPOCH_MIN = 946684800.0
OPERATOR_EPOCH_MAX = 4102444800.0
# `server router-health server --plan`:  reads the one wake router's `GET /health` on loopback
# 8794 and reduces it to fixed booleans, counts and reason words only, never a URL, key or text.
ROUTER_HEALTH_VERB = "router-health"
ROUTER_HEALTH_URL = "http://127.0.0.1:8794/health"
ROUTER_HEALTH_TIMEOUT = 5
ROUTER_HEALTH_MAX_BYTES = 256 * 1024
ROUTER_HEALTH_UNAVAILABLE = {
    "router_not_running": "the wake router is not listening on loopback 8794",
    "timeout": "reading the wake router health took too long",
    "bad_status": "the wake router answered with an unexpected status",
    "too_large": "the wake router health answer is larger than the allowed size",
    "not_json": "the wake router health answer is not a JSON object",
    "read_failed": "the wake router health could not be read",
}
# `server test-wake SEAT.LETTER.GENERATION.HOST`:  sends the seat's wake router one dry-run wake
# (`"test": true`) addressed to one exact chat of the letter registry, through the Eavesdropper's own
# `simple-chat daemon test-wake --letter`, run inside its container through the container's entrypoint
# (which loads the routine's variables from Infisical), and answers code words only.  The chat must be
# the one live registry row with that seat, letter, generation and host, read again just before
# anything is sent;  a chat that is gone or not one row is refused, and nothing goes to the router.
# The router picks as it would for a real wake and delivers nothing;  a pick of any other chat is a
# failed test, never a fallback.  The router appends one test receipt to its own log, so a run is a
# `--yes` under the action lock with an audit row.  Every word of the argv is a constant here except
# the seat and the letter, each checked against its own shape.
TEST_WAKE_VERB = "test-wake"
# The target word:  `CLAUDE.BB.2.S` (seat, letter, generation, host code).  A seat name holds no `.`.
TEST_WAKE_TARGET_RE = re.compile(
    r"(?P<seat>[A-Z0-9][A-Z0-9_-]{0,31})\.(?P<letter>[A-Z]{1,2})\.(?P<generation>[1-9][0-9]{0,5})"
    r"\.(?P<host>[MSCA])"
)
# What refuses a target before anything is sent, with the plain sentence for `detail`.
TEST_WAKE_TARGET_REFUSALS = {
    "target_gone": "no live chat in the letter registry has that seat, letter, generation and host",
    "target_ambiguous": "more than one live chat in the letter registry matches that target",
    "registry_unavailable": "the letter registry could not be read, so the target is not confirmed",
}
TEST_WAKE_ENTRYPOINT = "/app/scripts/simple_tools/server/entrypoint.sh"
# The command checks the route, reads the router's health and sends one wake, each bounded by the
# routine's own timeout;  the loader's Infisical fetch comes first.
TEST_WAKE_TIMEOUT = 90
TEST_WAKE_MAX_BYTES = 256 * 1024
# The reason words a test wake may answer with, each with the plain sentence for `detail`.  The
# command's own words for why nothing was sent are kept only when they are one of these.
TEST_WAKE_ERRORS = {
    "not_the_router": "the seat's routine is not the wake router, so nothing was sent",
    "router_unreachable": "the wake router gave no answer at the routine's host",
    "routine_not_configured": "the seat's routine variables are not set in the Eavesdropper",
    "routine_key_refused": "the seat's routine key was refused before sending",
    "routine_url_refused": "the seat's routine address was refused before sending",
    "not_accepted": "the wake router did not accept the dry run",
    "not_dry_run": "the routine answered, but not as the wake router's dry run",
    "no_pick": "the router answered the dry run and picked no chat, so a real wake would reach nobody",
    "letter_not_picked": "the router picked another chat than the addressed letter",
    "wrong_target": "the router picked another generation or host than the addressed chat",
    "seat_not_loaded": "the seat is not a loaded seat of the Eavesdropper",
    "no_routine": "the seat has no routine, so it has no router to test",
    "usage": "the Eavesdropper refused the test-wake request",
    "test_wake_failed": "the test wake stopped without an answer this helper could read;  it may have reached the router",
}
TEST_WAKE_UNAVAILABLE = {
    "docker_unavailable": "docker could not be run",
    "timeout": "the test wake took too long",
    "container_not_running": "the eavesdropper container is not running",
    "read_failed": "the test wake could not be run in the eavesdropper container",
    "too_large": "the test wake's answer is larger than the allowed size",
    "not_json": "the test wake's answer is not a JSON object",
}
# A router's pick and reason words (`picked`, `reason`, a health `reason`):  lower-case words joined
# by `-` or `_`, read up to the first `:` (`seat-not-served:start-error` is `seat-not-served`).
TEST_WAKE_WORD_RE = re.compile(r"[a-z][a-z0-9_-]{0,47}")
# `server pause TARGET`, `server pause-wakes TARGET` and `server resume TARGET` (AFC-832):  the
# Eavesdropper's own kill switch, `simple-chat daemon pause [--seat S] [--wakes-only]` and
# `simple-chat daemon resume [--seat S]`, run inside its container through the same entrypoint as
# test-wake.  TARGET is `server` (every seat) or one seat the Eavesdropper's status lists.  `pause`
# stops wakes and live interrupts and `pause-wakes` stops wakes only;  capture goes on under both.
# `resume server` lifts every pause and `resume SEAT` lifts that seat's own.  Pausing is only ever
# a deliberate, previewed gesture (Jay, Nov 17:  a Mac sign-in popup is not a reason to pause wake
# delivery), so nothing in this helper pauses on its own.  A run is a `--yes` under the action lock
# with one audit row, and its result is read back from the status the Eavesdropper publishes, never
# from what the command printed.  Every word of the argv is a constant here except the checked seat.
PAUSE_VERB = "pause"
PAUSE_WAKES_VERB = "pause-wakes"
RESUME_VERB = "resume"
PAUSE_VERBS = (PAUSE_VERB, PAUSE_WAKES_VERB, RESUME_VERB)
# A seat word is the Operator's own seat shape (`OPERATOR_SEAT_RE`, which Muster's
# `OpsCommandBuilder.isSeatName` mirrors).
PAUSE_SEAT_RE = re.compile(r"[A-Z0-9][A-Z0-9_-]{0,31}")
# The command runs through the container's entrypoint, which loads the listener's variables from
# Infisical before it starts (up to about 18 seconds a request when Infisical is slow), so it gets
# the bound `server test-wake` has.  It writes the pause file and returns;  the Eavesdropper
# publishes the state it then holds in its status within seconds, and the read-back waits for that
# at most PAUSE_CONFIRM_SECONDS.  The worst case, with both status reads, stays inside Muster's
# 180-second wait for a server run.
PAUSE_TIMEOUT = TEST_WAKE_TIMEOUT
PAUSE_MAX_BYTES = 16 * 1024
PAUSE_CONFIRM_SECONDS = 30
PAUSE_CONFIRM_EVERY = 2
PAUSE_ERRORS = {
    "seat_unknown": "the Eavesdropper's status lists no such seat",
    "status_unavailable": "the Eavesdropper's status could not be read, so the target is not confirmed",
    "not_paused": "that target has no pause to lift",
    "pause_unreadable": "the pause in force could not be read from the Eavesdropper's status, so nothing runs",
    # The drain procedure (docs/protocols/listener-drain.md) owns the pause file while its marker is
    # set:  `daemon pause` and `daemon resume` would replace or clear the marker, and its restore
    # would put back the bytes it saved over any other change.
    "drain_active": "a drain window is in force, and only the drain procedure's own restore lifts it",
    # `daemon pause` replaces the target's entry, so a wakes-only pause over a full one would let
    # live interrupts through again.
    "would_loosen": "a full pause is already in force there, and a wakes-only pause would loosen it",
    "not_confirmed": "the command ran, but the Eavesdropper's status did not show the change in time",
    "usage": "the Eavesdropper refused the request",
    "pause_failed": "the pause or resume stopped without an answer this helper could read;  it may have run",
}
PAUSE_UNAVAILABLE = {
    "docker_unavailable": "docker could not be run",
    "timeout": "the pause or resume took too long, and the Eavesdropper's status did not show the change;  it may still take effect",
    "container_not_running": "the eavesdropper container is not running",
    "read_failed": "the pause or resume could not be run in the eavesdropper container",
    "too_large": "the pause or resume printed more than the allowed size, and the Eavesdropper's status did not show the change;  it may still take effect",
}
# The `--from-muster` entry (`muster-exec`'s forced command).  The approval engine is the sibling
# file `muster_approval.py`, loaded by its fixed place (beside this file, in the installed layout and
# in a checkout alike) and never through sys.path.  The environment of this branch is fixed: nothing
# a caller sets can move a path, a key, the clock or a child's PATH.
MUSTER_ENTRY = "--from-muster"
MUSTER_MODULE_FILE = "muster_approval.py"
MUSTER_ROUTE = "from-muster"
MUSTER_VIA = "muster-ios"
MUSTER_CHILD_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
MUSTER_UPDATE_ROUTES = ("sudo-system-update", "root-system-update")
# The shared /etc/muster reader has one source file in the repository, `scripts/muster_agent/`, and the
# installer copies it flat beside the helper; the loader looks beside the helper first (the installed
# layout) and then in that folder (a checkout).
MUSTER_TRUST_FILES_NAME = "muster_trust_files.py"
MUSTER_AGENT_DIR = "muster_agent"
MUSTER_MODULE_MAX_BYTES = 512 * 1024
# What the audit names a Coolify resource when the application's name is not known (never a uuid).
COOLIFY_AUDIT_TARGET = "coolify resource"
# Section 4: a plan refusal's `reason` is the planner's own `error_code`, passed through unchanged.  These
# are the codes that count: the eight the spec names, then three of the same kind (the update recheck
# at run time and the two receipt codes of `update-status`) that it does not name yet.
MUSTER_PLANNER_CODES = (
    "update_busy",
    "authorization_unavailable",
    "update_route_unavailable",
    "update_executable_unavailable",
    "unit_status_unavailable",
    "unit_status_invalid",
    "unit_unavailable",
    "unit_type_unsupported",
    "update_route_changed",
    "receipt_context_mismatch",
    "receipt_context_unavailable",
)
# A refusal that has no code of its own gets one of these: the target, its action or the redeploy
# permission is not on the allowlist; the status report is missing, unsafe, stale, foreign or does not
# list the application; the resource policy's saved revision is not the one the request names.
MUSTER_PLAN_REASONS = MUSTER_PLANNER_CODES + ("allowlist_miss", "report_stale", "revision_stale")
MUSTER_AUDIT_VALUE_RE = re.compile(r"[A-Za-z0-9._@:-]{1,128}")
MUSTER_AUDIT_NAMES = (
    "route",
    "via",
    "jobId",
    "deviceId",
    "approvalNonce",
    "planSHA256",
    "errorCode",
    # An accepted trust-list chain (section 14, v5.3): the version now held, its body hash and the
    # version held before (null when none was).
    "trustListVersion",
    "trustListSHA256",
    "fromVersion",
)
# The one answer that needs no key, and the one a missing or untrusted module gives (server-route-spec
# section 13): every verifier treats it as unauthenticated.
MUSTER_UNSIGNED_ANSWER = {
    "protocol": "muster-helper/1",
    "kind": "refusal",
    "body": {"contract": "muster-signed-refusal/1", "errorCode": "helper_key_missing"},
    "keyId": None,
    "signature": None,
}
# pm2 runs the way Muster's own pm2 client runs it: a pinned node and the pm2 script,
# never a PATH lookup a caller could shadow.
NODE_CANDIDATES = ("/opt/homebrew/bin/node", "/usr/local/bin/node")
PM2_CANDIDATES = (
    "/opt/homebrew/lib/node_modules/pm2/bin/pm2",
    "/usr/local/lib/node_modules/pm2/bin/pm2",
)
# The Coolify token this control consumer reads:  the deploy-only token, named
# COOLIFY_DEPLOY_ONLY, in its own Infisical folder in the Fleet-OPS prod project.  The
# consumer's scoped service token is bound to that one folder, so the grant never
# reaches the project root and the token this consumer can never reach is the
# full-admin one.
COOLIFY_TOKEN_NAME = "COOLIFY_DEPLOY_ONLY"
COOLIFY_TOKEN_PATH = "/coolify-deploy-only-token"
COOLIFY_READER_MAX_OUTPUT_BYTES = 8192
INFISICAL_READER_NAME = "fleet_infisical.py"
INFISICAL_READER_MAX_BYTES = 512 * 1024
# Coolify answers on its own host; COOLIFY_BASE_URL may change the port or the scheme,
# never the host.
COOLIFY_DEFAULT_BASE = "http://127.0.0.1:8000"
# Coolify 4.x answers the deploy route with POST only, and a deploy-scoped token has no
# `read` permission, so the install check cannot ask Coolify for its version.  It asks
# the deploy route about the nil uuid, which can name no resource:  the answer is a
# not-found when the token is accepted for a deploy, and nothing is deployed.
COOLIFY_CHECK_UUID = "00000000-0000-4000-8000-000000000000"
# Coolify's own answer when the route answered and no resource carries the uuid.
COOLIFY_NO_RESOURCE = "No resources found"
COOLIFY_DEPLOY_PATH = "/api/v1/deploy?uuid=%s"
# The Infisical identity this service may be handed from the credential file, and nothing
# else from it.
CREDENTIAL_NAMES = ("FLEET_OPS_CONTROL_INFISICAL_TOKEN",)
SCOPED_TOKEN_NAME = CREDENTIAL_NAMES[0]

SHARED_AUTH_ENV_NAMES = frozenset(
    {
        "INFISICAL_TOKEN",
        "INFISICAL_AI_FLEET_COORDINATOR_TOKEN",
        "INFISICAL_WRITE_TOKEN",
        "INFISICAL_CLIENT_ID",
        "INFISICAL_CLIENT_SECRET",
        "INFISICAL_AUTOMATION_CLIENT_ID",
        "INFISICAL_AUTOMATION_CLIENT_SECRET",
        "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID",
        "INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET",
        "INFISICAL_SHARED_CLIENT_ID",
        "INFISICAL_SHARED_CLIENT_SECRET",
        "WISE_RELAY_INFISICAL_TOKEN",
    }
)
CREDENTIALS_MAX_BYTES = 8 * 1024
COMMAND_TIMEOUT = 90
SECRET_TIMEOUT = 30
HTTP_TIMEOUT = 30
SUDO = "/usr/bin/sudo"
UPDATE_SYSTEMCTL = "/usr/bin/systemctl"
FLEET_CLI_UPDATE_UNIT = "fleet-cli-git-update.service"
UPDATE_PROBE_TIMEOUT = 3
UPDATE_POLL_ATTEMPTS = 25
UPDATE_POLL_INTERVAL = 0.5
UPDATE_VERIFY_SECONDS = 12
UPDATE_STATUS_RE = re.compile(r"fleet-cli\.([0-9a-f]{32})\.(0|[1-9][0-9]{0,19})")
UINT64_MAX = (1 << 64) - 1
AUDIT_CONTEXT_MAX_BYTES = 1024 * 1024
UPDATE_PROPERTIES = (
    "LoadState",
    "ActiveState",
    "SubState",
    "Job",
    "Type",
    "InvocationID",
    "Result",
    "ExecMainCode",
    "ExecMainStatus",
    "ExecMainStartTimestampMonotonic",
    "ExecMainExitTimestampMonotonic",
)
# `server unit-status UNIT --plan`: one `systemctl [--user] show` of a listed unit, asked for these
# properties and no others.  A timer has no main process, so it is not asked for a last exit time
# (systemd has no such property on it and prints none), and a service has no next elapse or last
# trigger.  A timer is asked instead for when it last fired its job and when it fires next.
UNIT_STATUS_PROPERTIES = ("LoadState", "ActiveState", "SubState", "Result")
UNIT_STATUS_SERVICE_PROPERTIES = UNIT_STATUS_PROPERTIES + ("ExecMainExitTimestamp",)
UNIT_STATUS_TIMER_PROPERTIES = UNIT_STATUS_PROPERTIES + (
    "NextElapseUSecRealtime",
    "LastTriggerUSec",
)
# What the reader keeps of the output: a real answer is a few hundred bytes, so one byte past this
# is a refusal and never a truncated read (the capped runner keeps the tail of what it is given).
UNIT_STATUS_MAX_BYTES = 4096
UNIT_STATUS_TIMEOUT = 10
# systemd's state words (`active`, `start-pre`, `auto-restart`, `exit-code`, `start-limit-hit`...):
# lowercase letters, digits and dashes.  Anything else is not passed on.
UNIT_STATE_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
# `--timestamp=unix` spells a time `@SECONDS`; `0`, `@0`, `n/a` and an empty value mean "never".
UNIT_TIME_RE = re.compile(r"@([0-9]{1,20})")
UNIT_TIME_UNSET = ("", "n/a", "0")
# The load states that mean the unit is not there to be read, in systemd's words.
UNIT_NOT_LOADED = ("not-found", "masked", "error", "bad-setting")
# The words an allowlist entry's optional `role` may use (the collector's own list), and the shape of
# its optional `stopConsequence`: one line of printable ASCII, at most 200 characters, no leading or
# trailing space.  Neither is used by the helper; it checks them so that a bad one cannot reach Muster.
# The copy therefore stays plain ASCII with ordinary spaces (no U+00A0 sentence gap), because a value
# that breaks the rule refuses the whole allowlist and the installer checks only schemaVersion.
UNIT_ROLES = ("reporting", "updater")
STOP_CONSEQUENCE_RE = re.compile(r"[\x21-\x7e](?:[\x20-\x7e]{0,198}[\x21-\x7e])?")
# The only variables a launchctl or systemctl child sees.  A pm2 child also needs
# PM2_HOME, which names a directory and never a credential.
CHILD_ENV_KEEP = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "PM2_HOME",
)


class Refused(Exception):
    """The request is not allowed.  The text is a fixed phrase that names no secret."""

    def __init__(self, message, *, error_code=None, reason=None):
        super().__init__(message)
        self.error_code = error_code
        # For the `--from-muster` route only (server-route-spec section 4): one of its four
        # plan-refusal reasons.  A refusal that has none is not a plan refusal there.
        self.reason = reason or (error_code if error_code in MUSTER_PLANNER_CODES else None)


class Failed(Exception):
    """An allowed command ran and did not succeed.

    `completed` is how many commands of the plan finished before this one, when the run
    was a chain;  None when it was not."""

    def __init__(self, message, *, error_code=None, completed=None, timed_out=False):
        super().__init__(message)
        self.error_code = error_code
        self.completed = completed
        # True when the action was started and its end could not be observed (a command killed at its
        # time limit, a request that may have been sent and got no answer, or a mutating request
        # answered with a server error).  The `--from-muster` route calls such a run `unknown`, never
        # `failed` (server-route-spec section 13); no answer carries it.
        self.timed_out = timed_out


# MARK: - The allowlist


def load_config(path=CONFIG_PATH):
    """The allowlist, checked entry by entry.  Any malformed entry refuses the whole file,
    so a typo can never widen what is allowed."""
    try:
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > CONFIG_MAX_BYTES:
            raise Refused("the allowlist is not a regular file")
        with open(path, encoding="utf-8") as handle:
            doc = json.load(handle)
    except Refused:
        raise
    except (OSError, ValueError):
        raise Refused("the allowlist cannot be read") from None
    return validate_config(doc)


def validate_config(doc):
    def bad(what):
        raise Refused(f"the allowlist is malformed ({what})")

    if not isinstance(doc, dict) or doc.get("schemaVersion") != SCHEMA_VERSION:
        bad("schemaVersion")
    mac = doc.get("mac") or {}
    server = doc.get("server") or {}
    if not isinstance(mac, dict) or not isinstance(server, dict):
        bad("sections")
    agents = {}
    for row in _rows(mac.get("agents"), bad, "mac.agents"):
        if not isinstance(row, dict) or not isinstance(row.get("label"), str):
            bad("mac.agents")
        label = row["label"]
        if not LABEL_RE.fullmatch(label) or label in agents:
            bad("mac.agents label")
        agents[label] = _actions(row, bad)
        _notes(row, bad)
    pm2_apps = {}
    for row in _rows(mac.get("pm2Apps"), bad, "mac.pm2Apps"):
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            bad("mac.pm2Apps")
        name = row["name"]
        if not PM2_RE.fullmatch(name) or name in pm2_apps:
            bad("mac.pm2Apps name")
        pm2_apps[name] = _actions(row, bad)
        _notes(row, bad)
    units = {}
    for row in _rows(server.get("units"), bad, "server.units"):
        if not isinstance(row, dict) or not isinstance(row.get("unit"), str):
            bad("server.units")
        unit = row["unit"]
        if not UNIT_RE.fullmatch(unit) or unit in units or row.get("scope") not in SCOPES:
            bad("server.units unit")
        units[unit] = {
            "scope": row["scope"],
            "actions": _actions(row, bad),
            "logsUnit": _logs_unit(row, unit, bad),
        }
        _notes(row, bad)
    # The units that are read and granted nothing: `server unit-status` may read them and no other
    # verb names them.  A unit named in both lists keeps its `units` entry.
    watch = {}
    for row in _rows(server.get("watch"), bad, "server.watch"):
        if not isinstance(row, dict) or not isinstance(row.get("unit"), str):
            bad("server.watch")
        unit = row["unit"]
        if not UNIT_RE.fullmatch(unit) or row.get("scope") not in SCOPES:
            bad("server.watch unit")
        known = units.get(unit) or watch.get(unit)
        if known is not None and known["scope"] != row["scope"]:
            # One name in two scopes: a status request names a unit and no scope, so it could not
            # tell which of the two it was asking about.
            bad("server.watch scope")
        if unit not in units:
            watch.setdefault(unit, {"scope": row["scope"]})
    updates = {}
    for row in _rows(server.get("updates"), bad, "server.updates"):
        if not isinstance(row, dict):
            bad("server.updates")
        name, unit = row.get("name"), row.get("unit")
        if (
            not isinstance(name, str)
            or not UPDATE_RE.fullmatch(name)
            or name in updates
            or not isinstance(unit, str)
            or not UNIT_RE.fullmatch(unit)
            or not unit.endswith(".service")
            or row.get("scope") not in SCOPES
        ):
            bad("server.updates entry")
        updates[name] = {"unit": unit, "scope": row["scope"]}
    coolify = server.get("coolify") or {}
    if not isinstance(coolify, dict) or not isinstance(coolify.get("redeploy", False), bool):
        bad("server.coolify")
    if type(server.get("resourcePolicy", False)) is not bool:
        bad("server.resourcePolicy")
    raw_vm = server.get("botfleetVm")
    botfleet_vm = None
    if raw_vm is not None:
        if not isinstance(raw_vm, dict):
            bad("server.botfleetVm")
        vm_target = raw_vm.get("target")
        vm_container = raw_vm.get("container")
        vm_port = raw_vm.get("port")
        vm_actions = raw_vm.get("actions")
        if (
            not isinstance(vm_target, str)
            or not VM_TARGET_RE.fullmatch(vm_target)
            or not isinstance(vm_container, str)
            or not VM_CONTAINER_RE.fullmatch(vm_container)
            or type(vm_port) is not int
            or not (1024 <= vm_port <= 65535)
            or not isinstance(vm_actions, list)
            or not vm_actions
            or any(not isinstance(a, str) for a in vm_actions)
            or len(set(vm_actions)) != len(vm_actions)
            or any(a not in VM_ACTIONS for a in vm_actions)
        ):
            bad("server.botfleetVm")
        botfleet_vm = {
            "target": vm_target,
            "container": vm_container,
            "port": vm_port,
            "actions": list(vm_actions),
        }
    return {
        "agents": agents,
        "pm2": pm2_apps,
        "units": units,
        "watch": watch,
        "updates": updates,
        "redeploy": bool(coolify.get("redeploy", False)),
        "resourcePolicy": server.get("resourcePolicy", False),
        "botfleetVm": botfleet_vm,
    }


def _actions(row, bad):
    actions = row.get("actions")
    if not isinstance(actions, list) or not actions or any(a not in ACTIONS for a in actions):
        bad("actions")
    return tuple(actions)


def _rows(value, bad, what):
    """The entries of one allowlist list: `value` when it is a list, an empty list when the key is
    absent or empty (Python's truth rule, as every `or` default here reads it and as Muster's own
    reader of the file does), and a refusal for anything else, so that a list given as a number, a
    string, a flag or an object is a malformed file and not a traceback that takes every verb down."""
    if not value:
        return []
    if not isinstance(value, list):
        bad(f"{what} is not a list")
    return value


def _logs_unit(row, unit, bad):
    """The unit `server logs` reads the journal of, for the allowlist entry `row` of `unit`.

    An entry may name it (`logsUnit`, a unit name of the same safe shape, read in the entry's own
    scope).  Otherwise a timer reads the service it starts, `x.timer` reading `x.service`, because a
    timer's own journal holds only Started and Stopped, and any other unit reads itself."""
    if "logsUnit" in row:
        logs_unit = row["logsUnit"]
        if not isinstance(logs_unit, str) or not UNIT_RE.fullmatch(logs_unit):
            bad("server.units logsUnit")
        return logs_unit
    if unit.endswith(".timer"):
        # The unit name already matched UNIT_RE, so its stem and the new suffix do too.
        return unit[: -len(".timer")] + ".service"
    return unit


def _notes(row, bad):
    """Check the owner copy an entry may carry: `role` (one word of UNIT_ROLES) and `stopConsequence`
    (what stopping it costs, one line of printable ASCII).  The helper acts on neither, so a bad one
    refuses the file rather than reach Muster."""
    if "role" in row and (not isinstance(row["role"], str) or row["role"] not in UNIT_ROLES):
        bad("role")
    if "stopConsequence" in row and (
        not isinstance(row["stopConsequence"], str)
        or not STOP_CONSEQUENCE_RE.fullmatch(row["stopConsequence"])
    ):
        bad("stopConsequence")


# MARK: - Running things


def run_command(
    argv,
    timeout=COMMAND_TIMEOUT,
    env=None,
    want_stdout=False,
    max_bytes=None,
    combine_stderr=False,
):
    """(exit status, captured bytes).  An argv list, never a shell.

    With `max_bytes` the capture itself is capped, keeping only the last bytes.  A timeout
    is status 124 and a missing binary 127, like a shell would say.  Stderr is discarded
    unless explicitly merged for bounded private classification by the update path."""
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        raise Refused("internal: not an argv list")
    if want_stdout and max_bytes:
        return _run_capped(argv, timeout, env, max_bytes, combine_stderr=combine_stderr)
    try:
        proc = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if want_stdout else subprocess.DEVNULL,
            stderr=subprocess.STDOUT if combine_stderr and want_stdout else subprocess.DEVNULL,
            timeout=timeout,
            env=env,
            cwd="/",
            check=False,
            shell=False,
        )
    except subprocess.TimeoutExpired:
        return 124, b""
    except OSError:
        return 127, b""
    return proc.returncode, (proc.stdout or b"") if want_stdout else b""


def _run_capped(argv, timeout, env, max_bytes, combine_stderr=False):
    """Capture stdout without ever holding more than its last `max_bytes` bytes."""
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if combine_stderr else subprocess.DEVNULL,
            env=env,
            cwd="/",
            shell=False,
        )
    except OSError:
        return 127, b""
    kept = bytearray()
    selector = None
    timed_out = False
    try:
        deadline = time.monotonic() + timeout
        fd = proc.stdout.fileno()
        selector = selectors.DefaultSelector()
        selector.register(fd, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            if not selector.select(remaining):
                timed_out = True
                break
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            kept += chunk
            if len(kept) > max_bytes:
                del kept[: len(kept) - max_bytes]
        if not timed_out:
            try:
                proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                timed_out = True
        if timed_out:
            _kill_and_reap(proc)
            return 124, b""
        return proc.returncode, bytes(kept)
    except BaseException:
        # This is a bounded journal/status capture or update submission.  Keep its
        # lifetime inside this call even when capture or waiting is interrupted.
        try:
            if proc.poll() is None:
                _kill_and_reap(proc)
        except BaseException:  # noqa: BLE001, S110 - Preserve the original interruption.
            pass
        raise
    finally:
        if selector is not None:
            try:
                selector.close()
            except BaseException:  # noqa: BLE001, S110 - Best-effort cleanup must preserve the result.
                pass
        try:
            proc.stdout.close()
        except BaseException:  # noqa: BLE001, S110 - Preserve the original interruption.
            pass


def _kill_and_reap(proc):
    """Kill `proc` and wait for it, but never without a limit: a child that will not die is left
    to the system instead of holding this helper forever."""
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=KILL_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        pass


def run_bounded_read(argv, timeout, env, max_bytes, stderr_max=DOCKER_STDERR_MAX, data=None):
    """(exit status, stdout, stderr, over).  An argv list, never a shell, stdin closed, or, with
    `data`, a pipe that is fed those bytes and then closed.  The input is written from the same
    loop that reads the output, a piece at a time and never waiting on the child alone, so a
    short write is carried on, a child that fills its output before it has read its input cannot
    stall the two of them, and a child that never reads ends at the timeout like any other.  A
    child that closes its input early is left to say why by its exit status.

    Stdout is never held beyond `max_bytes`: the first byte past the limit kills the child at
    once and answers `over` (True) with no stdout, so a huge file costs neither memory nor the
    whole timeout.  Stderr is read alongside (so a chatty child cannot stall on a full pipe) and
    only its first `stderr_max` bytes are kept, for a caller that classifies it and never repeats
    it.  A timeout is status 124 and a program that cannot start is 127.  After a kill the wait
    for the child is bounded."""
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        raise Refused("internal: not an argv list")
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd="/",
            shell=False,
        )
    except OSError:
        return 127, b"", b"", False
    out = bytearray()
    err = bytearray()
    over = False
    timed_out = False
    selector = selectors.DefaultSelector()
    pending = memoryview(data) if data is not None else None
    try:
        deadline = time.monotonic() + timeout
        selector.register(proc.stdout, selectors.EVENT_READ, "out")
        selector.register(proc.stderr, selectors.EVENT_READ, "err")
        if pending is not None:
            if len(pending):
                os.set_blocking(proc.stdin.fileno(), False)
                selector.register(proc.stdin, selectors.EVENT_WRITE, "in")
            else:
                proc.stdin.close()
        while selector.get_map() and not over:
            remaining = deadline - time.monotonic()
            events = selector.select(remaining) if remaining > 0 else []
            if not events:
                timed_out = True
                break
            for key, _ in events:
                if key.data == "in":
                    try:
                        sent = os.write(key.fd, pending[:65536])
                    except BlockingIOError:
                        continue
                    except OSError:
                        # The child closed its end:  nothing more can be given to it.
                        sent = len(pending)
                    pending = pending[sent:]
                    if not len(pending):
                        selector.unregister(key.fileobj)
                        proc.stdin.close()
                    continue
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                if key.data == "out":
                    out += chunk
                    if len(out) > max_bytes:
                        over = True
                        break
                elif len(err) < stderr_max:
                    err += chunk[: stderr_max - len(err)]
        if not (over or timed_out):
            try:
                proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                timed_out = True
        if over:
            _kill_and_reap(proc)
            return -9, b"", bytes(err), True
        if timed_out:
            _kill_and_reap(proc)
            return 124, b"", bytes(err), False
        return proc.returncode, bytes(out), bytes(err), False
    except BaseException:
        try:
            if proc.poll() is None:
                _kill_and_reap(proc)
        except BaseException:  # noqa: BLE001, S110 - Preserve the original interruption.
            pass
        raise
    finally:
        try:
            selector.close()
        except BaseException:  # noqa: BLE001, S110 - Best-effort cleanup must preserve the result.
            pass
        # `stdin` is only there when the child was given input.
        for stream in (proc.stdout, proc.stderr, getattr(proc, "stdin", None)):
            try:
                if stream is not None:
                    stream.close()
            except BaseException:  # noqa: BLE001, S110 - Preserve the original interruption.
                pass


class NoAnswer(int):
    """Zero, the status of a GET that got no answer, and `sent` true: the request may have reached
    the server (a timeout, a reset, an answer cut short), so its effect cannot be told.  A plain 0 is
    a GET that never left (a refused connection, a name that did not resolve, a bad URL)."""

    sent = True


def http_request(url, headers, method="GET", timeout=HTTP_TIMEOUT, body=None):
    """(status, body) of one request, or (0, "") when there was no answer.

    The body is bounded and returned because the install check has to tell a refused
    token from a route that no longer answers.  The caller never logs it.

    A `NoAnswer` (it is 0 too) means the request may have been sent.  `urllib.request` is imported
    here and not at the top of the file so that `ssl`, the proxy variables and the opener are set up
    only when a GET is made, after the `--from-muster` branch has emptied the environment.  That is
    all it does: OpenSSL reads its configuration when `hashlib` is imported at the top of the file,
    before the environment is emptied, so a clean start comes from the forced command line, which
    starts the interpreter with an empty environment (the module docstring of `muster_approval`)."""
    import http.client
    import socket
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        """Never follow a 3xx: the token must not be sent to another origin."""

        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        request = urllib.request.Request(
            url,
            data=body if body is not None else (b"" if method == "POST" else None),
            method=method,
            headers=headers,
        )
    except ValueError:
        return 0, ""
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(64 * 1024)
            return response.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(64 * 1024)
        except (http.client.HTTPException, OSError):
            # A truncated or reset error body is not the status:  the status is what the
            # caller needs,  and an empty body is an empty body.
            raw = b""
        return exc.code, raw.decode("utf-8", "replace")
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(exc, ValueError) or isinstance(
            reason, (ConnectionRefusedError, socket.gaierror, FileNotFoundError, PermissionError)
        ):
            return 0, ""
        return NoAnswer(0), ""


def http_get(url, headers, timeout=HTTP_TIMEOUT):
    """(status, body) of one GET, or (0, "") when there was no answer."""
    return http_request(url, headers, "GET", timeout)


def http_post_request(url, headers, timeout=HTTP_TIMEOUT):
    """(status, body) of one POST with no body, or (0, "") when there was no answer."""
    return http_request(url, headers, "POST", timeout)


def _declared_length(response):
    """The response's Content-Length as a non-negative int, or None when it has none."""
    headers = getattr(response, "headers", None)
    try:
        value = headers.get("Content-Length") if headers is not None else None
        length = int(value) if value is not None else None
    except (AttributeError, TypeError, ValueError):
        return None
    return length if length is not None and length >= 0 else None


def _read_router_health_body(response, max_bytes, deadline):
    """Read an HTTP health response body within ``max_bytes`` and ``deadline``."""
    raw_fp = getattr(response, "fp", None)
    sock = getattr(getattr(raw_fp, "raw", None), "_sock", None)
    read_fn = getattr(response, "read1", None) or getattr(raw_fp, "read1", None) or response.read
    chunks = bytearray()
    limit = max_bytes + 1
    is_closed = getattr(response, "isclosed", None)
    declared = _declared_length(response)
    while len(chunks) < limit:
        # A body with a Content-Length is complete once that many bytes are read.  Reading on
        # would wait on a kept-alive socket (Python 3.9's read1 never closes a known-length
        # response), or set a timeout on the socket http.client already closed (3.11 and
        # later), which fails with a bad file descriptor.
        if declared is not None and len(chunks) >= declared:
            break
        if chunks and is_closed is not None and is_closed():
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("router health read deadline exceeded")
        if sock is not None and hasattr(sock, "settimeout") and sock.fileno() != -1:
            sock.settimeout(remaining)
        size = min(4096, limit - len(chunks))
        if declared is not None:
            size = min(size, declared - len(chunks))
        chunk = read_fn(size)
        if not chunk:
            break
        chunks.extend(chunk)
    return bytes(chunks)


def _validate_router_health_json_limits(document, max_depth=16, max_nodes=10000):
    """Reject deeply nested or element-heavy decoded JSON iteratively."""
    nodes = 0
    stack = [(document, 0)]
    while stack:
        value, depth = stack.pop()
        nodes += 1
        if nodes > max_nodes or depth > max_depth:
            raise ValueError("not_json")
        if isinstance(value, dict):
            stack.extend((child, depth + 1) for child in value.values())
        elif isinstance(value, list):
            stack.extend((child, depth + 1) for child in value)


def read_router_health_http(
    url=ROUTER_HEALTH_URL,
    timeout=ROUTER_HEALTH_TIMEOUT,
    max_bytes=ROUTER_HEALTH_MAX_BYTES,
):
    """`(document, reason)` from loopback `GET /health` without proxy or redirect use."""
    import http.client
    import socket
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    try:
        request = urllib.request.Request(url, method="GET")
    except ValueError:
        return None, "read_failed"
    deadline = time.monotonic() + timeout
    try:
        with opener.open(request, timeout=timeout) as response:
            body = _read_router_health_body(response, max_bytes, deadline)
    except urllib.error.HTTPError as exc:
        try:
            if exc.code != 503:
                return None, "bad_status"
            body = _read_router_health_body(exc, max_bytes, deadline)
        except (socket.timeout, TimeoutError):
            return None, "timeout"
        except (OSError, ValueError, http.client.HTTPException):
            return None, "read_failed"
        finally:
            try:
                exc.close()
            except Exception:
                pass
    except (socket.timeout, TimeoutError):
        return None, "timeout"
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return None, "timeout"
        if isinstance(reason, ConnectionRefusedError):
            return None, "router_not_running"
        return None, "read_failed"
    if len(body) > max_bytes:
        return None, "too_large"
    try:
        document = json.loads(body.decode("utf-8"))
        _validate_router_health_json_limits(document)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None, "not_json"
    if not isinstance(document, dict) or not isinstance(document.get("seats"), dict):
        return None, "not_json"
    return document, None


class Context:
    """Everything that touches the machine, so the tests can replace each piece."""

    def __init__(
        self,
        platform=None,
        uid=None,
        home=None,
        environ=None,
        runner=None,
        http=None,
        http_post=None,
        now=None,
        config_path=CONFIG_PATH,
        status_path=None,
        audit_path=None,
        credentials_path=None,
        pm2_node=None,
        pm2_script=None,
        sleep=None,
        monotonic=None,
        reader=None,
        stdin=None,
        router_health=None,
        http_post_json=None,
    ):
        self.platform = platform or sys.platform
        self.uid = os.getuid() if uid is None else uid
        self.home = Path(home) if home else Path.home()
        self.environ = dict(os.environ if environ is None else environ)
        self.runner = runner or run_command
        # One injectable HTTP path:  a POST goes through the same seam, so a test that
        # replaces `http` replaces every request the script makes.  The seam's
        # signature is (url, headers, method, timeout, body).  `http_post` is the
        # body-less POST adapter for the legacy callers that send no body, so its
        # default keeps the original three-argument call;  a POST that carries a
        # body goes through `http_post_json`, whose adapters both forward the
        # body and the timeout to the seam.
        self.http = http or http_request
        self.http_post = http_post or (
            lambda url, headers, body=None, timeout=HTTP_TIMEOUT: self.http(
                url, headers, method="POST"
            )
        )
        if http_post_json is not None:
            self.http_post_json = http_post_json
        elif http_post is not None:
            self.http_post_json = lambda url, headers, body, timeout=BOTFLEET_VM_TIMEOUT: http_post(
                url, headers, body=body, timeout=timeout
            )
        else:
            self.http_post_json = lambda url, headers, body, timeout=BOTFLEET_VM_TIMEOUT: self.http(
                url, headers, method="POST", timeout=timeout, body=body
            )
        self.now = now or time.time
        self.config_path = config_path
        self.status_path = status_path or (
            self.home / ".local" / "state" / "fleet-tools" / "server-status.json"
        )
        self.credentials_path = credentials_path or (
            self.home / ".config" / "fleet-tools" / "ops-control.env"
        )
        self.audit_path = audit_path or (
            self.home / ".local" / "state" / "fleet-tools" / "ops-audit.jsonl"
        )
        self.pm2_node = pm2_node
        self.pm2_script = pm2_script
        self.sleep = sleep or time.sleep
        self.monotonic = monotonic or time.monotonic
        # The bounded reader of `server eavesdropper-status` (see run_bounded_read).
        self.reader = reader or run_bounded_read
        # The bounded read of this process's own standard input (`server eavesdropper-settings`).
        self.stdin = stdin or read_bounded_stdin
        self.router_health = router_health or read_router_health_http

    def child_env(self):
        env = {k: v for k, v in self.environ.items() if k in CHILD_ENV_KEEP}
        env.setdefault("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
        if self.platform.startswith("linux") and "XDG_RUNTIME_DIR" not in env:
            # `systemctl --user` from an ssh forced command needs the user manager's socket.
            runtime = f"/run/user/{self.uid}"
            if os.path.isdir(runtime):
                env["XDG_RUNTIME_DIR"] = runtime
        return env

    def pm2_env(self):
        env = self.child_env()
        env.setdefault("PM2_HOME", str(self.home / ".pm2"))
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        return env


# MARK: - Building the commands


def _launchd_running(output):
    # Only the exact requested service's top-level fields carry its state.
    states = re.findall(rb"^\tstate = ([^\r\n]*)$", output, re.MULTILINE)
    pids = re.findall(rb"^\tpid = ([^\r\n]*)$", output, re.MULTILINE)
    return (
        states == [b"running"]
        and len(pids) == 1
        and re.fullmatch(rb"[1-9][0-9]{0,9}", pids[0]) is not None
        and int(pids[0]) <= 2_147_483_647
    )


def mac_commands(ctx, config, action, label):
    if not ctx.platform.startswith("darwin"):
        raise Refused("mac verbs run only on the Mac")
    if not LABEL_RE.fullmatch(label or ""):
        raise Refused("the label is not a valid launchd label")
    allowed = config["agents"].get(label)
    if allowed is None:
        raise Refused("the label is not in the allowlist")
    if action not in allowed:
        raise Refused("that action is not allowed for this label")
    domain = f"gui/{ctx.uid}"
    service = f"{domain}/{label}"
    checking_restart = action == "restart"
    status, observed = ctx.runner(
        [LAUNCHCTL, "print", service],
        timeout=15,
        env=ctx.child_env(),
        want_stdout=checking_restart,
        max_bytes=64 * 1024 if checking_restart else None,
    )
    loaded = status == 0
    if checking_restart and (not loaded or not _launchd_running(observed)):
        raise Refused("launchd could not confirm this agent is running")
    if action == "stop":
        return ([[LAUNCHCTL, "bootout", service]] if loaded else []), (
            "stopped" if loaded else "not loaded, nothing to stop"
        )
    if loaded:
        argv = [LAUNCHCTL, "kickstart"] + (["-k"] if action == "restart" else []) + [service]
        return [argv], "loaded"
    plist = ctx.home / "Library" / "LaunchAgents" / f"{label}.plist"
    try:
        info = os.lstat(plist)
    except OSError:
        raise Refused("the agent is not installed") from None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != ctx.uid or info.st_mode & 0o022:
        raise Refused("the agent's plist is not a private regular file")
    return [
        [LAUNCHCTL, "bootstrap", domain, str(plist)],
        [LAUNCHCTL, "kickstart", service],
    ], "not loaded, bootstrapping it"


def _systemctl():
    for candidate in SYSTEMCTL_CANDIDATES:
        if os.path.isfile(candidate):
            return candidate
    return SYSTEMCTL_CANDIDATES[0]


def _systemctl_argv(scope, *rest):
    return [_systemctl()] + (["--user"] if scope == "user" else []) + list(rest)


def server_unit_commands(ctx, config, action, unit):
    _server_only(ctx)
    if not UNIT_RE.fullmatch(unit or ""):
        raise Refused("the unit is not a valid unit name")
    entry = config["units"].get(unit)
    if entry is None:
        raise Refused("the unit is not in the allowlist", reason="allowlist_miss")
    if action not in entry["actions"]:
        raise Refused("that action is not allowed for this unit", reason="allowlist_miss")
    return [_systemctl_argv(entry["scope"], action, unit)], f"{entry['scope']} unit"


def _journalctl():
    for candidate in JOURNALCTL_CANDIDATES:
        if os.path.isfile(candidate):
            return candidate
    return JOURNALCTL_CANDIDATES[0]


def server_logs_commands(ctx, config, unit):
    _server_only(ctx)
    if not UNIT_RE.fullmatch(unit or ""):
        raise Refused("the unit is not a valid unit name")
    entry = config["units"].get(unit)
    if entry is None:
        raise Refused("the unit is not in the allowlist", reason="allowlist_miss")
    # The journal of the entry's `logsUnit`: the service a timer starts, else the unit itself.
    argv = (
        [_journalctl()]
        + (["--user"] if entry["scope"] == "user" else [])
        + ["-u", entry["logsUnit"], "-n", str(LOG_MAX_LINES), "--no-pager"]
    )
    return [argv], f"last {LOG_MAX_LINES} journal lines, read only"


def truncate_logs(raw):
    """(text, kept journal line count) for a logs `--yes` answer.  At most the last
    LOG_MAX_LINES lines and at most LOG_MAX_BYTES bytes, with the truncation
    note first when anything was cut.  The note is not a journal line, so the count
    is journal lines only, which is how every consumer words it."""
    truncated = len(raw) > LOG_MAX_BYTES
    if truncated:
        raw = raw[-LOG_MAX_BYTES:]
        # Drop a partial first line the byte cut may have made.
        cut = raw.find(b"\n")
        if cut >= 0:
            raw = raw[cut + 1 :]
    text = raw.decode("utf-8", "replace")
    lines = text.splitlines(keepends=True)
    if len(lines) > LOG_MAX_LINES:
        truncated = True
        lines = lines[-LOG_MAX_LINES:]
    kept = "".join(lines)
    if truncated:
        kept = LOG_TRUNCATED_NOTE + "\n" + kept
    return kept, len(lines)


def _docker():
    for candidate in DOCKER_CANDIDATES:
        if os.path.isfile(candidate):
            return candidate
    return DOCKER_CANDIDATES[0]


def _module_trusted(info, owners):
    """True when an opened module file or folder is owned by one of `owners` and neither group
    nor others can write it."""
    return info.st_uid in owners and not info.st_mode & 0o022


def _read_module_source(ctx, parts=(REDUCED_STATUS_NAME,), max_bytes=REDUCED_STATUS_MAX_BYTES):
    """The bytes of a module under the helper's own folder, or None when it is missing or not
    trusted.  `parts` is its path below that folder (the reducer by default) and `max_bytes` its
    size limit.

    The folder and then the file are opened with O_NOFOLLOW (so a symlink is refused), both are
    judged by fstat on the descriptor that was opened, and the bytes are read from that same
    descriptor: the path is never looked at again, so a file swapped in afterwards changes
    nothing.  A folder owned by TRUSTED_MODULE_UID is the installed layout (the file must be that
    owner's as well); any other folder is a checkout and may also be the calling account's,
    file and folder both.  The file is opened non-blocking, so a pipe put in its place is refused
    by its type instead of waiting."""
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    cloexec = getattr(os, "O_CLOEXEC", 0)
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow | cloexec
    opened = []
    try:
        fd = os.open(str(HELPER_DIR), directory_flags)
        opened.append(fd)
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode):
            return None
        installed = info.st_uid == TRUSTED_MODULE_UID
        owners = (TRUSTED_MODULE_UID,) if installed else (TRUSTED_MODULE_UID, ctx.uid)
        # A checkout folder must be the calling account's own, or root's: nobody else's.
        if not _module_trusted(info, (TRUSTED_MODULE_UID, ctx.uid)):
            return None
        for folder in parts[:-1]:
            # A folder below the helper's own (the checkout's `muster_agent/`) is held to the same
            # owner and mode rule, opened without following a link.
            fd = os.open(folder, directory_flags, dir_fd=fd)
            opened.append(fd)
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode) or not _module_trusted(info, owners):
                return None
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | nofollow | cloexec, dir_fd=fd)
        opened.append(file_fd)
        info = os.fstat(file_fd)
        if not stat.S_ISREG(info.st_mode) or not _module_trusted(info, owners):
            return None
        if info.st_size > max_bytes:
            return None
        chunks = []
        total = 0
        while True:
            chunk = os.read(file_fd, 65536)
            if not chunk:
                return b"".join(chunks)
            total += len(chunk)
            if total > max_bytes:
                return None
            chunks.append(chunk)
    except OSError:
        return None
    finally:
        for descriptor in opened:
            try:
                os.close(descriptor)
            except OSError:
                pass


def _load_reduced_status(ctx):
    """The reduced_status module, or None when it cannot be trusted or loaded.

    The bytes come from `_read_module_source` and are compiled and run in memory into a fresh
    module object: no import system, no sys.path (so no module of the same name can be put
    in front of it), no __pycache__ and no second open of the path."""
    source = _read_module_source(ctx)
    if source is None:
        return None
    try:
        code = compile(source, REDUCED_STATUS_NAME, "exec", dont_inherit=True)
        module = types.ModuleType("reduced_status")
        exec(code, module.__dict__)  # noqa: S102 - the bytes were just judged trusted
    except (Exception, SystemExit):  # noqa: BLE001 - any load failure is the same answer
        return None
    return module if callable(getattr(module, "reduce_status", None)) else None


def _docker_env(config_dir):
    """The whole environment of the docker call: nothing from the caller's."""
    return {
        "PATH": DOCKER_PATH,
        "DOCKER_HOST": DOCKER_HOST,
        "DOCKER_CONFIG": config_dir,
        "HOME": config_dir,
    }


def _docker_failure(stderr):
    """The reason word for a `docker exec` that exited non-zero.  Only the start of stderr is
    looked at, and only to compare it with docker's known phrases for a container that is not
    there or not running; anything else is `read_failed`, and the text is never kept."""
    text = (stderr or b"")[:DOCKER_STDERR_MAX].decode("utf-8", "replace").lower()
    if any(phrase in text for phrase in DOCKER_NOT_RUNNING_PHRASES):
        return "container_not_running"
    return "read_failed"


def read_eavesdropper_status(ctx):
    """(the status.json document, None) or (None, a reason word from EAVESDROPPER_UNAVAILABLE).

    One argv, run without a shell and without sudo:
    `docker exec --user simpletools eavesdropper /bin/cat /data/listener/status.json`.  The environment is
    pinned (`_docker_env`, with an empty private temporary directory as the docker config), the
    read stops at the first byte past the limit and answers `too_large` at once, and the reason
    word is all a caller learns of a failure: docker's own words are only compared with known
    phrases, never kept.

    Privilege: the caller's account reaches the docker socket (root:docker, mode 0660) through its
    membership of the `docker` group, so no sudo, no sudoers entry and no root shell is used.
    `--user simpletools` runs `cat` as the container's own unprivileged account, which owns the
    0600 file, so the read is no wider than that account's.  The container, the user and the
    path are constants here, so no word from a request can reach docker."""
    return _read_container_json(
        ctx,
        [EAVESDROPPER_CAT, EAVESDROPPER_STATUS_PATH],
        EAVESDROPPER_READ_TIMEOUT,
        EAVESDROPPER_STATUS_MAX_BYTES,
    )


def _read_container_json(ctx, words, timeout, max_bytes):
    """(the JSON object one fixed command in the eavesdropper container printed, None) or (None, a
    reason word).  `words` is the command, and every caller passes constants of this file.

    The argv is `docker exec --user simpletools eavesdropper` and then `words`, run without a
    shell and without sudo, with the pinned environment of `_docker_env` and an empty private
    temporary directory as the docker config.  The read stops at the first byte past `max_bytes`
    (`too_large`), and docker's own words are only compared with known phrases, never kept."""
    argv = [_docker(), "exec", "--user", EAVESDROPPER_USER, EAVESDROPPER_CONTAINER] + list(words)
    try:
        scratch = tempfile.TemporaryDirectory(prefix="fleet-ops-docker-")
    except OSError:
        return None, "docker_unavailable"
    with scratch as config_dir:
        status, out, err, over = ctx.reader(
            argv,
            timeout=timeout,
            env=_docker_env(config_dir),
            max_bytes=max_bytes,
        )
    if over:
        return None, "too_large"
    if status == 127:
        return None, "docker_unavailable"
    if status == 124:
        return None, "timeout"
    if status != 0:
        return None, _docker_failure(err)
    try:
        document = json.loads((out or b"").decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None, "not_json"
    if not isinstance(document, dict):
        return None, "not_json"
    return document, None


def read_bounded_stdin(
    max_bytes=EAVESDROPPER_SETTINGS_REQUEST_MAX_BYTES, timeout=EAVESDROPPER_SETTINGS_STDIN_TIMEOUT
):
    """The bytes on standard input, or None when there are more than `max_bytes` or they do not
    end inside `timeout` seconds.  Nothing to read (closed, a terminal, /dev/null) is b""."""
    try:
        fd = sys.stdin.fileno()
        if os.isatty(fd):
            return b""
    except (AttributeError, OSError, ValueError):
        return b""
    chunks = []
    total = 0
    deadline = time.monotonic() + timeout
    selector = selectors.DefaultSelector()
    try:
        try:
            selector.register(fd, selectors.EVENT_READ)
        except (OSError, ValueError):
            return b""
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                return None
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                return None
            if not chunk:
                return b"".join(chunks)
            total += len(chunk)
            if total > max_bytes:
                return None
            chunks.append(chunk)
    finally:
        selector.close()


def load_eavesdropper_settings_allowlist(ctx):
    """The eavesdropper settings allowlist document, or Refused.

    It is read from beside this helper by `_read_module_source`, so the same owner and mode rule
    holds as for a module:  a file another account could write is not an allowlist.  Only its
    outer shape is judged here;  the editor judges every entry, and refuses the whole file for a
    key that can never be listed."""
    raw = _read_module_source(
        ctx, (EAVESDROPPER_SETTINGS_ALLOWLIST_NAME,), EAVESDROPPER_SETTINGS_ALLOWLIST_MAX_BYTES
    )
    if raw is None:
        raise Refused(
            "the eavesdropper settings allowlist is missing or not trusted",
            error_code="allowlist_unavailable",
        )
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        doc = None
    if not isinstance(doc, dict) or not isinstance(doc.get("applyEnabled"), bool):
        raise Refused(
            "the eavesdropper settings allowlist cannot be read", error_code="allowlist_invalid"
        )
    return doc


def _load_eavesdropper_settings_editor(ctx):
    """The editor module, loaded from its judged bytes like the reducer, or Refused.

    It needs Python 3.11 (`tomllib`):  an older interpreter is refused here, by name, and the
    container route, which runs the module inside the image, does not come this way."""
    source = _read_module_source(
        ctx, EAVESDROPPER_SETTINGS_EDITOR_PARTS, EAVESDROPPER_SETTINGS_EDITOR_MAX_BYTES
    )
    module = None
    if source is not None:
        try:
            code = compile(
                source, EAVESDROPPER_SETTINGS_EDITOR_PARTS[-1], "exec", dont_inherit=True
            )
            module = types.ModuleType("eavesdropper_settings_edit")
            # The module finds this checkout's `simple_tools` from its own place.
            module.__file__ = str(HELPER_DIR.joinpath(*EAVESDROPPER_SETTINGS_EDITOR_PARTS))
            exec(code, module.__dict__)  # noqa: S102 - the bytes were just judged trusted
        except (Exception, SystemExit):  # noqa: BLE001 - any load failure is the same answer
            module = None
    if module is None or not callable(getattr(module, "run_request", None)):
        raise Refused(
            "the eavesdropper settings editor is missing, not trusted or needs Python 3.11",
            error_code="editor_unavailable",
        )
    return module


def _settings_refusal(source="operator_settings_bootstrap"):
    sources = {
        SETTINGS_PROJECT,
        SETTINGS_WRITER,
        "operator_settings_bootstrap",
        "operator_settings_store",
        "operator_settings_image",
        "operator_settings_grant",
        "fleet_infisical.py",
    }
    source = source if source in sources else "operator_settings_bootstrap"
    refusal = Refused(
        "the settings bootstrap is unavailable: " + source, error_code="bootstrap_unavailable"
    )
    refusal.settings_source = source
    return refusal


def _settings_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise _settings_refusal()
            result[key] = value
        return result

    try:
        if len(raw) > SETTINGS_BOOTSTRAP_MAX:
            raise _settings_refusal()
        value = json.loads(raw, object_pairs_hook=pairs)
        pending = [(value, 0)]
        count = 0
        while pending:
            item, depth = pending.pop()
            count += 1
            if depth > SETTINGS_BOOTSTRAP_DEPTH or count > SETTINGS_BOOTSTRAP_NODES:
                raise _settings_refusal()
            if isinstance(item, dict):
                pending.extend((child, depth + 1) for pair in item.items() for child in pair)
            elif isinstance(item, list):
                pending.extend((child, depth + 1) for child in item)
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise _settings_refusal() from None


@contextlib.contextmanager
def _settings_directory(ctx, create=False):
    import pwd

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    opened = []
    try:
        home = Path(pwd.getpwuid(ctx.uid).pw_dir)
        if not home.is_absolute() or ".." in home.parts:
            raise _settings_refusal()
        fd = os.open("/", flags)
        opened.append(fd)
        components = (*home.parts[1:], ".config", "fleet-tools")
        for index, name in enumerate(components):
            if create and index >= len(home.parts) - 1:
                try:
                    os.mkdir(name, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            fd = os.open(name, flags, dir_fd=fd)
            opened.append(fd)
            info = os.fstat(fd)
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid not in (0, ctx.uid)
                or info.st_mode & 0o022
            ):
                raise _settings_refusal()
        info = os.fstat(fd)
        if info.st_uid != ctx.uid or stat.S_IMODE(info.st_mode) != 0o700:
            raise _settings_refusal()
        yield fd
    except OSError:
        raise _settings_refusal() from None
    finally:
        for fd in reversed(opened):
            os.close(fd)


def _settings_read(parent, name, uid):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != uid
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size > SETTINGS_BOOTSTRAP_MAX
        ):
            raise _settings_refusal()
        raw = bytearray()
        while chunk := os.read(fd, 4096):
            raw.extend(chunk)
            if len(raw) > SETTINGS_BOOTSTRAP_MAX:
                raise _settings_refusal()
        after = os.fstat(fd)
        fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        if len(raw) > SETTINGS_BOOTSTRAP_MAX or any(
            getattr(info, field) != getattr(after, field) for field in fields
        ):
            raise _settings_refusal()
        return bytes(raw), info.st_ino
    finally:
        os.close(fd)


def _settings_publish(parent, name, raw):
    temporary = ".operator-settings-" + secrets.token_hex(16)
    fd = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent
    )
    try:
        os.fchmod(fd, 0o600)
        remaining = memoryview(raw)
        while remaining:
            count = os.write(fd, remaining)
            if count <= 0:
                raise _settings_refusal()
            remaining = remaining[count:]
        os.fsync(fd)
        # link is atomic and refuses an existing destination; replace would overwrite it.
        os.link(temporary, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
    finally:
        os.close(fd)
        os.unlink(temporary, dir_fd=parent)
        os.fsync(parent)


def _settings_values(raw):
    try:
        values = {}
        for line in raw.decode("ascii").splitlines():
            key, separator, value = line.partition("=")
            if (
                not separator
                or key not in (SETTINGS_PROJECT, SETTINGS_WRITER)
                or key in values
                or any(c.isspace() or c in "\"'" for c in value)
            ):
                raise _settings_refusal()
            if not value:
                raise _settings_refusal(key)
            values[key] = value
        for name in (SETTINGS_PROJECT, SETTINGS_WRITER):
            if not values.get(name):
                raise _settings_refusal(name)
        if (
            set(values) != {SETTINGS_PROJECT, SETTINGS_WRITER}
            or not re.fullmatch(
                r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", values[SETTINGS_PROJECT]
            )
            or not values[SETTINGS_WRITER].startswith("st.")
            or not 20 <= len(values[SETTINGS_WRITER]) <= 8192
        ):
            raise _settings_refusal()
        return values
    except (UnicodeError, KeyError, TypeError):
        raise _settings_refusal() from None


def _settings_container(ctx, target=EAVESDROPPER_CONTAINER):
    with tempfile.TemporaryDirectory(prefix="fleet-ops-docker-") as scratch:
        status, out, _, over = ctx.reader(
            [_docker(), "inspect", "--format", "{{.Id}} {{.Image}} {{.State.Running}}", target],
            timeout=5,
            env=_docker_env(scratch),
            max_bytes=256,
        )
    try:
        cid, image, running = out.decode("ascii").strip().split(" ")
    except (ValueError, UnicodeError):
        raise _settings_refusal() from None
    if (
        status
        or over
        or not SETTINGS_CID_RE.fullmatch(cid)
        or not SETTINGS_IMAGE_RE.fullmatch(image)
        or running != "true"
    ):
        raise _settings_refusal()
    return cid, image


def _settings_writer_request(ctx, request):
    """Image/CID qualification precedes the only writer-store open."""
    values = {}
    source = "operator_settings_store"
    try:
        with _settings_directory(ctx) as parent:
            source = "operator_settings_image"
            raw, _ = _settings_read(parent, SETTINGS_IMAGE, ctx.uid)
            image = _settings_json(raw)
            if (
                not isinstance(image, dict)
                or set(image) != {"protocol", "imageID", "storeInode"}
                or image["protocol"] != "operator-settings-image/1"
                or not isinstance(image["imageID"], str)
                or not SETTINGS_IMAGE_RE.fullmatch(image["imageID"])
                or type(image["storeInode"]) is not int
                or image["storeInode"] <= 0
            ):
                raise _settings_refusal(source)
            cid, actual_image = _settings_container(ctx)
            if actual_image != image["imageID"]:
                raise _settings_refusal(source)
            source = "operator_settings_store"
            raw, inode = _settings_read(parent, SETTINGS_STORE, ctx.uid)
            if inode != image["storeInode"]:
                raise _settings_refusal(source)
            values = _settings_values(raw)
            if _settings_container(ctx, cid) != (cid, actual_image):
                raise _settings_refusal()
            envelope = json.dumps(
                dict(protocol="operator-settings-bootstrap/1", request=request, bootstrap=values),
                separators=(",", ":"),
            ).encode()
            if len(envelope) > SETTINGS_BOOTSTRAP_MAX:
                raise _settings_refusal()
            return cid, envelope
    except (OSError, Refused) as exc:
        reported = getattr(exc, "settings_source", source)
        raise _settings_refusal(
            source if reported == "operator_settings_bootstrap" else reported
        ) from None
    finally:
        values.clear()
        raw = envelope = b""


def receive_settings_bootstrap(ctx):
    """Local installer only; credentials remain unusable until grant/image checks pass."""
    values = {}
    raw = None
    source = "operator_settings_bootstrap"
    try:
        raw = ctx.stdin()
        if not ctx.platform.startswith("linux") or ctx.uid == 0:
            raise _settings_refusal()
        if raw is None or len(raw) > SETTINGS_BOOTSTRAP_MAX:
            raise _settings_refusal()
        envelope = _settings_json(raw)
        if (
            not isinstance(envelope, dict)
            or set(envelope) != {"protocol", "imageID", "bootstrap"}
            or envelope["protocol"] != "operator-settings-install/1"
            or not isinstance(envelope["imageID"], str)
            or not SETTINGS_IMAGE_RE.fullmatch(envelope["imageID"])
            or not isinstance(envelope["bootstrap"], dict)
            or any(not isinstance(value, str) for value in envelope["bootstrap"].values())
        ):
            raise _settings_refusal()
        for name in (SETTINGS_PROJECT, SETTINGS_WRITER):
            if not envelope["bootstrap"].get(name):
                raise _settings_refusal(name)
        if set(envelope["bootstrap"]) != {SETTINGS_PROJECT, SETTINGS_WRITER}:
            raise _settings_refusal()
        payload = "".join(
            key + "=" + envelope["bootstrap"][key] + "\n"
            for key in (SETTINGS_PROJECT, SETTINGS_WRITER)
        ).encode("ascii")
        values = _settings_values(payload)
        source = "operator_settings_image"
        cid, image = _settings_container(ctx)
        if image != envelope["imageID"]:
            raise _settings_refusal()
        source = "fleet_infisical.py"
        reader = _load_infisical_reader(ctx)
        source = "operator_settings_store"
        with _settings_directory(ctx, create=True) as parent:
            # Do not overwrite either half of an existing or incomplete handoff.
            for name in (SETTINGS_STORE, SETTINGS_IMAGE):
                try:
                    os.stat(name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise _settings_refusal()
            _settings_publish(parent, SETTINGS_STORE, payload)
            stored, inode = _settings_read(parent, SETTINGS_STORE, ctx.uid)
            values.clear()
            values = _settings_values(stored)
            original = reader.validate_service_metadata

            def finite_grant(metadata, project, paths, permissions):
                original(metadata, project, paths, permissions)
                expiry = datetime.datetime.fromisoformat(
                    metadata["expiresAt"].replace("Z", "+00:00")
                )
                if expiry > datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(
                    days=90
                ):
                    raise _settings_refusal()

            source = "operator_settings_grant"
            reader.validate_service_metadata = finite_grant
            try:
                reader.verify_service_token(
                    values[SETTINGS_WRITER],
                    values[SETTINGS_PROJECT],
                    "/operator-settings",
                    {},
                    writer=True,
                    deadline=time.monotonic() + 20,
                )
            finally:
                reader.validate_service_metadata = original
            source = "operator_settings_image"
            if _settings_container(ctx, cid) != (cid, image):
                raise _settings_refusal()
            metadata = dict(protocol="operator-settings-image/1", imageID=image, storeInode=inode)
            _settings_publish(parent, SETTINGS_IMAGE, json.dumps(metadata).encode())
        return {"ok": True, "result": "installed"}, 0
    except Exception as exc:  # noqa: BLE001 - only fixed source names become an answer
        reported = getattr(exc, "settings_source", source)
        refusal = _settings_refusal(
            source if reported == "operator_settings_bootstrap" else reported
        )
        answer = {
            "ok": False,
            "result": "refused",
            "errorCode": "bootstrap_unavailable",
            "unavailableSource": refusal.settings_source,
        }
        if refusal.settings_source in (SETTINGS_PROJECT, SETTINGS_WRITER):
            answer["requiredBinding"] = refusal.settings_source
        return answer, 2
    finally:
        values.clear()
        raw = payload = stored = b""
        if "envelope" in locals() and isinstance(envelope, dict):
            if isinstance(envelope.get("bootstrap"), dict):
                envelope["bootstrap"].clear()
            envelope.clear()


def run_eavesdropper_settings_editor_in_container(ctx, request):
    """(the editor's answer document, its exit status) for `request`, run inside the eavesdropper
    container, or Failed.

    No shell or sudo; requests travel on stdin with a pinned Docker environment.
    Writer actions additionally require the private store and qualified image, use the
    captured container ID, and pass one private envelope to the same editor process.
    No caller or credential selects an argv, file path or destination."""
    try:
        payload = json.dumps(
            request, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError):
        # A `--set` value is read as TOML, which has dates, times, `inf` and `nan`;  JSON has
        # none of them.  The editor refuses those at the source;  this is the same refusal at the
        # boundary, so a value that cannot travel is never a fault.
        raise Refused(
            "the request holds a value that cannot be sent:  a date, a time or a number that is "
            "not finite",
            error_code="value_not_allowed",
        ) from None
    if len(payload) > EAVESDROPPER_SETTINGS_REQUEST_MAX_BYTES:
        raise Refused("the request is too large", error_code="request_too_large")
    target, flag = EAVESDROPPER_CONTAINER, "--request-stdin"
    if request.get("action") in ("save", "initialize", "reconcile"):
        target, payload = _settings_writer_request(ctx, request)
        flag = "--bootstrap-request-stdin"
    argv = [
        _docker(),
        "exec",
        "-i",
        "--user",
        EAVESDROPPER_USER,
        target,
        EAVESDROPPER_SETTINGS_EDITOR_PYTHON,
        "-I",
        EAVESDROPPER_SETTINGS_EDITOR_PATH,
        flag,
    ]
    try:
        scratch = tempfile.TemporaryDirectory(prefix="fleet-ops-docker-")
    except OSError:
        raise Failed("docker cannot be run", error_code="docker_unavailable") from None
    with scratch as config_dir:
        try:
            status, out, err, over = ctx.reader(
                argv,
                timeout=EAVESDROPPER_SETTINGS_EDIT_TIMEOUT,
                env=_docker_env(config_dir),
                max_bytes=EAVESDROPPER_SETTINGS_ANSWER_MAX_BYTES,
                data=payload,
            )
        finally:
            payload = b""
    if over:
        raise Failed("the editor's answer is too large", error_code="too_large")
    if status == 127:
        raise Failed("docker cannot be run", error_code="docker_unavailable")
    if status == 124:
        # The edit may have been made:  the caller reads the settings back before trying again.
        raise Failed("the editor did not finish in time", error_code="timeout", timed_out=True)
    try:
        document = json.loads((out or b"").decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        document = None
    if not isinstance(document, dict) or document.get("tool") != EAVESDROPPER_SETTINGS_VERB:
        if status != 0 and _docker_failure(err) == "container_not_running":
            raise Failed(
                "the eavesdropper container is not running", error_code="container_not_running"
            )
        raise Failed(
            "the image has no eavesdropper settings editor, or it gave no answer",
            error_code="editor_unavailable",
        )
    return document, (status if status in (0, 1, 2) else 1)


_SETTINGS_UNKNOWN_TYPE_RE = re.compile(r"^([A-Za-z0-9_.*-]+) needs a type from ")

# The spec types the Eavesdropper's settings editor learned after the oldest
# image this host still runs.  An image that predates one of them refuses the
# whole request, and only an entry of one of these types may be dropped to let
# the rest of the request through:  the editor's own answer names the entry,
# but the host decides from its own allowlist whether that entry may go, so a
# wrong or hostile answer cannot weaken the allowlist entry by entry.  `seats`
# came with the notes_queue seat lists (AFC-2341).
_SETTINGS_NEWLY_ADDED_TYPES = frozenset({"seats"})

# The actions that may ask the editor again after it refused the allowlist.
# `get` and `plan` write nothing;  `save`, `initialize` and `reconcile` carry
# the request identity that makes a repeat of the request a replay in the
# canonical writer's ledger.  `apply` writes the live file and has no
# identity, so it keeps its refusal.
_SETTINGS_RETRY_ACTIONS = ("get", "plan", "save", "initialize", "reconcile")


def _strip_unknown_allowlist_entry(allowlist, where):
    """Drop the allowlist entry `where` names;  return (("seat"|table, name), report) or None.

    The editor in a not-yet-redeployed container image predates a spec type
    the host allowlist now uses (for example `seats`) and refuses the whole
    request for it.  Dropping only that entry leaves it unreadable and
    unwritable through the old editor — fail closed for that one key — while
    every known setting keeps working until the image catches up.  Only an
    entry of a newly added type may be dropped:  the editor's answer names
    the entry, but the host decides from its own allowlist whether that entry
    may go.  Only the exact path shapes the editor names are handled, for the
    same reason:  a table entry (`table.name`), a table sub-key
    (`table.name.key`), a seat entry (`seat.*.name`) or a seat sub-key
    (`seat.*.name.key`).  A deeper path names nothing the editor produces, so
    it is refused rather than guessed at, and a corrupt entry is not an
    unknown type, and its refusal stands.  The report is the full `where`
    path, so a dropped sub-key does not read as its whole parent entry.
    When the last sub-key of a parent entry goes, the parent goes with it,
    so no empty parent spec reaches the editor."""
    if not isinstance(allowlist, dict) or not isinstance(where, str):
        return None

    def newly_added(spec):
        """True for a spec whose type the editor learned after the oldest image."""
        return (
            isinstance(spec, dict)
            and isinstance(spec.get("type"), str)
            and spec["type"] in _SETTINGS_NEWLY_ADDED_TYPES
        )

    parts = where.split(".")
    if parts[0] == "seat":
        if len(parts) not in (3, 4) or parts[1] != "*":
            # Not a path shape the editor names, so nothing is dropped.
            return None
        seat = allowlist.get("seat")
        if not isinstance(seat, dict):
            return None
        if len(parts) == 3:
            spec = seat.get(parts[2])
            return (
                (("seat", parts[2]), where)
                if newly_added(spec) and seat.pop(parts[2], None) is not None
                else None
            )
        spec = seat.get(parts[2])
        keys = spec.get("keys") if isinstance(spec, dict) else None
        sub = keys.get(parts[3]) if isinstance(keys, dict) else None
        if isinstance(keys, dict) and newly_added(sub) and keys.pop(parts[3], None) is not None:
            if not keys:
                # The parent has no sub-key left:  drop it whole, so no empty
                # parent spec reaches the editor (it refuses "%s needs its keys").
                seat.pop(parts[2], None)
                return (("seat", parts[2]), "seat.*.%s" % parts[2])
            return (("seat", parts[2]), where)
        return None
    tables = allowlist.get("tables")
    if not isinstance(tables, dict) or len(parts) not in (2, 3):
        return None
    entries = tables.get(parts[0])
    if not isinstance(entries, dict):
        return None
    if len(parts) == 2:
        spec = entries.get(parts[1])
        return (
            ((parts[0], parts[1]), where)
            if newly_added(spec) and entries.pop(parts[1], None) is not None
            else None
        )
    spec = entries.get(parts[1])
    keys = spec.get("keys") if isinstance(spec, dict) else None
    sub = keys.get(parts[2]) if isinstance(keys, dict) else None
    if isinstance(keys, dict) and newly_added(sub) and keys.pop(parts[2], None) is not None:
        if not keys:
            # The parent has no sub-key left:  drop it whole, so no empty parent
            # spec reaches the editor (it refuses "%s needs its keys").
            entries.pop(parts[1], None)
            return ((parts[0], parts[1]), "%s.%s" % (parts[0], parts[1]))
        return ((parts[0], parts[1]), where)
    return None


def _set_touches(changes, stripped, remove=None):
    """True when the request targets the dropped allowlist entry itself.

    `stripped` is `_strip_unknown_allowlist_entry`'s return:  ((table, name),
    where).  A whole-entry drop blocks any set or removal under that entry.
    A nested sub-key drop blocks a set whose table value carries that
    sub-key, a removal naming it, and a removal of the whole parent entry
    (which takes the dropped sub-key's stored value with it):  sibling keys
    in the same parent entry keep working on retry."""
    if not isinstance(stripped, (list, tuple)) or len(stripped) != 2:
        return True
    (table, name), where = stripped
    parts = str(where).split(".") if isinstance(where, str) else []
    nested = len(parts) == 4 if table == "seat" else len(parts) == 3
    dropped = parts[-1] if nested else None
    for key in changes or ():
        key_parts = str(key).split(".")
        if table == "seat":
            if not (len(key_parts) >= 3 and key_parts[0] == "seat" and key_parts[2] == name):
                continue
        elif not (len(key_parts) >= 2 and key_parts[0] == table and key_parts[1] == name):
            continue
        if not nested:
            return True
        value = None
        try:
            value = (changes or {})[key]
        except (TypeError, AttributeError):
            value = None
        if not isinstance(value, dict) or dropped in value:
            return True
    for key in remove or ():
        key_parts = str(key).split(".")
        if table == "seat":
            if len(key_parts) == 4 and key_parts[0] == "seat" and key_parts[2] == name:
                if not nested or key_parts[3] == dropped:
                    return True
            elif len(key_parts) == 3 and key_parts[0] == "seat" and key_parts[2] == name:
                # A whole-parent removal takes the dropped sub-key's stored
                # value with it, so it keeps the original refusal, the same
                # way a whole-entry drop does.
                return True
        elif len(key_parts) == 3 and key_parts[0] == table and key_parts[1] == name:
            if not nested or key_parts[2] == dropped:
                return True
        elif len(key_parts) == 2 and key_parts[0] == table and key_parts[1] == name:
            # A whole-parent removal takes the dropped sub-key's stored value
            # with it, so it keeps the original refusal.
            return True
    return False


def eavesdropper_settings(
    ctx, action, changes, expect=None, file=None, remove=None, request_id=None, created_at=None
):
    """(answer fields, exit status) of one eavesdropper-settings request, or Refused / Failed.

    `file` runs the editor in this process on that file;  without it the editor runs in the
    server's container.  The fields are the usual `ok`, `result`, `detail` (and `errorCode`), the
    editor's whole answer as `eavesdropperSettings`, and a plain-text `output` for a terminal."""
    if action not in EAVESDROPPER_SETTINGS_ACTIONS:
        raise Refused("unsupported eavesdropper settings action")
    request = {"action": action, "allowlist": load_eavesdropper_settings_allowlist(ctx)}
    if action in ("save", "initialize", "reconcile"):
        request.update(requestID=request_id, requestCreatedAt=created_at)
    if action not in ("get", "initialize", "reconcile"):
        if not isinstance(changes, dict) or not changes:
            raise Refused("name at least one setting to change", error_code="usage")
        request["set"] = changes
        if remove:
            request["remove"] = list(remove)
    if action in ("save", "initialize") and expect is not None:
        request["expectBaseSHA256"] = expect
    elif action == "apply" and expect is not None:
        request["expectPlanSHA256"] = expect
    if file is not None:
        module = _load_eavesdropper_settings_editor(ctx)
        try:
            document, code = module.run_request(request, path=file)
        except Exception:  # noqa: BLE001 - the editor answers its own refusals;  this is a fault
            raise Failed(
                "the eavesdropper settings editor failed", error_code="editor_failed"
            ) from None
    skipped_allowlist = []
    if file is None:
        _server_only(ctx)
        document, code = run_eavesdropper_settings_editor_in_container(ctx, request)
        # An editor image that predates a host allowlist spec type refuses
        # the whole request (`allowlist_invalid`, "<key> needs a type from
        # ...").  Drop only the named entry and retry, unless the request
        # itself wants that entry:  then the original refusal stands, so a
        # change is never silently dropped.
        for _ in range(16):
            if document.get("errorCode") != "allowlist_invalid":
                break
            if document.get("replaced") or document.get("rolledBack"):
                # The editor's answer says it touched the file, so this refusal
                # came after a side effect:  a retry would repeat it.
                break
            if action not in _SETTINGS_RETRY_ACTIONS:
                # An action that can act twice does not ask again:  `apply`
                # writes the live file and carries no request identity.
                break
            match = _SETTINGS_UNKNOWN_TYPE_RE.match(str(document.get("detail") or ""))
            if match is None:
                break
            stripped = _strip_unknown_allowlist_entry(request["allowlist"], match.group(1))
            if stripped is None or _set_touches(
                request.get("set"), stripped, request.get("remove")
            ):
                break
            skipped_allowlist.append(stripped[1])
            document, code = run_eavesdropper_settings_editor_in_container(ctx, request)
    result = document.get("result")
    if result not in EAVESDROPPER_SETTINGS_RESULTS or not isinstance(document.get("ok"), bool):
        raise Failed("the editor's answer is not one this helper knows", error_code="editor_failed")
    fields = {"ok": document["ok"], "result": result, "eavesdropperSettings": document}
    error = document.get("errorCode")
    if isinstance(error, str) and EAVESDROPPER_SETTINGS_CODE_RE.fullmatch(error):
        fields["errorCode"] = error
    check = document.get("check") if isinstance(document.get("check"), dict) else {}
    lines = []
    if result == "read":
        settings = document.get("settings") if isinstance(document.get("settings"), dict) else {}
        fields["detail"] = "%d allowlisted settings" % len(settings)
        lines = [
            "%s = %s" % (key, json.dumps(settings[key], sort_keys=True)) for key in sorted(settings)
        ]
    elif document["ok"]:
        changed = document.get("changes") if isinstance(document.get("changes"), list) else []
        if result == "unchanged":
            fields["detail"] = "every setting is already as asked"
        elif result == "planned":
            fields["detail"] = (
                "%d setting(s) would change; the Eavesdropper would %s the result"
                % (
                    len(changed),
                    "take" if check.get("ok") else "NOT take",
                )
            )
        elif result == "initialized":
            fields["detail"] = (
                "canonical settings initialized and read back; runtime source is not activated"
            )
        elif result == "saved":
            fields["detail"] = "saved to Infisical and verified by the listener"
        else:
            reload = document.get("reload") if isinstance(document.get("reload"), dict) else {}
            fields["detail"] = "%d setting(s) changed; %s" % (
                len(changed),
                str(reload.get("code") or "reload_skipped").replace("_", " "),
            )
        lines = [str(line) for line in document.get("diff") or []]
        plan_hash = document.get("planSHA256")
        if (
            result == "planned"
            and isinstance(plan_hash, str)
            and EAVESDROPPER_SETTINGS_PLAN_SHA256_RE.fullmatch(plan_hash)
        ):
            # The apply must name this hash (`--expect`, or `expectPlanSHA256` over ssh), so a
            # plan in plain text says it too, not only the JSON answer.
            lines.append("planSHA256: " + plan_hash)
        for change in changed:
            # A sub-key a whole-table value drops is said in words, not left to the diff.
            removes = change.get("removes") if isinstance(change, dict) else None
            if isinstance(removes, list) and removes:
                lines.append("removes: " + ", ".join(str(name) for name in removes))
    else:
        fields["detail"] = str(document.get("detail") or result)[:400]
    lines += ["check: " + str(problem) for problem in check.get("problems") or []]
    if skipped_allowlist:
        fields["skippedAllowlist"] = skipped_allowlist
        fields["detail"] = (
            str(fields.get("detail") or result)
            + "; %d allowlist entr%s the server editor does not know yet left out"
            % (len(skipped_allowlist), "y was" if len(skipped_allowlist) == 1 else "ies were")
        )[:400]
    if lines:
        fields["output"] = "\n".join(lines) + "\n"
    return fields, code


def eavesdropper_settings_request_from_stdin(ctx, mode):
    """(action, changes, removals, expected plan hash) of a `server eavesdropper-settings` request.

    Standard input is empty (a get, with `--plan` only) or one JSON object with `set`, an
    optional `remove` list (the sub-keys a whole-table value is meant to drop) and, for an
    apply, `expectPlanSHA256`.  Anything else is refused.  Empty means it ended:
    an input the caller leaves open (a plain `ssh` from a terminal, without `-n` or
    `</dev/null`) is refused when the bounded read gives up, never taken for a get.

    An apply (`--yes`) must carry the plan's hash as `expectPlanSHA256`.  Without it the request
    is refused (`plan_hash_required`), and with a value that is not 64 lowercase hex characters
    it is refused (`plan_hash_invalid`).  Both refusals come before the action lock and before
    the container is called."""
    raw = ctx.stdin()
    if raw is None:
        raise Refused(
            "the request on standard input is too large or did not end;  for a get, close it "
            "(the -n option of ssh, or </dev/null)",
            error_code="usage",
        )
    if not raw.strip():
        if mode != "plan":
            raise Refused("an apply needs the changes on standard input", error_code="usage")
        return "get", None, None, None, None, None
    try:
        request = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        request = None
    request_id = created_at = None
    if isinstance(request, dict) and request.get("action") in ("save", "initialize", "reconcile"):
        request_id, created_at = request.get("requestID"), request.get("requestCreatedAt")
        try:
            if not isinstance(request_id, str) or str(uuid.UUID(request_id)) != request_id:
                raise ValueError()
        except (ValueError, AttributeError):
            raise Refused(
                "a canonical requestID is required", error_code="request_id_required"
            ) from None
        if type(created_at) is not int or created_at <= 0:
            raise Refused("requestCreatedAt is required", error_code="request_time_required")
    if isinstance(request, dict) and request.get("action") == "reconcile":
        if set(request) != {"action", "requestID", "requestCreatedAt"} or mode != "yes":
            raise Refused(
                "reconcile requires --yes and the original request identity only",
                error_code="usage",
            )
        return "reconcile", None, None, None, request_id, created_at
    if isinstance(request, dict) and request.get("action") == "initialize":
        if (
            set(request) != {"action", "expectBaseSHA256", "requestID", "requestCreatedAt"}
            or mode != "yes"
        ):
            raise Refused(
                "initialize requires --yes and the runtime-file revision only", error_code="usage"
            )
        expected = request["expectBaseSHA256"]
        if not isinstance(expected, str) or not EAVESDROPPER_SETTINGS_PLAN_SHA256_RE.fullmatch(
            expected
        ):
            raise Refused("initialize requires expectBaseSHA256", error_code="version_required")
        return "initialize", None, None, expected, request_id, created_at
    if (
        not isinstance(request, dict)
        or set(request)
        - {
            "action",
            "set",
            "remove",
            "expectPlanSHA256",
            "expectBaseSHA256",
            "requestID",
            "requestCreatedAt",
        }
        or not isinstance(request.get("set"), dict)
        or not request["set"]
        or not isinstance(request.get("remove", []), list)
    ):
        raise Refused(
            "standard input must be one JSON object with a non-empty set", error_code="usage"
        )
    if request.get("action") == "save":
        expected = request.get("expectBaseSHA256")
        if mode != "yes" or request.get("expectPlanSHA256") is not None:
            raise Refused("save requires --yes and a canonical revision", error_code="usage")
        if not isinstance(expected, str) or not EAVESDROPPER_SETTINGS_PLAN_SHA256_RE.fullmatch(
            expected
        ):
            raise Refused("save requires expectBaseSHA256", error_code="version_required")
        return "save", request["set"], request.get("remove"), expected, request_id, created_at
    if set(request) & {"action", "expectBaseSHA256", "requestID", "requestCreatedAt"}:
        raise Refused("unknown settings action or revision field", error_code="usage")
    expect = request.get("expectPlanSHA256")
    if mode != "yes":
        if expect is not None:
            raise Refused("expectPlanSHA256 belongs to an apply", error_code="usage")
    elif expect is None:
        raise Refused(
            "an apply must carry the plan's hash as expectPlanSHA256;  run --plan first",
            error_code="plan_hash_required",
        )
    elif not isinstance(expect, str) or not EAVESDROPPER_SETTINGS_PLAN_SHA256_RE.fullmatch(expect):
        raise Refused(
            "expectPlanSHA256 must be the plan's planSHA256, 64 lowercase hex characters",
            error_code="plan_hash_invalid",
        )
    action = "plan" if mode == "plan" else "apply"
    return action, request["set"], request.get("remove"), expect, None, None


# MARK: - The server Operator's sessions and wakes (read only)


def _operator_stamp(epoch):
    return datetime.datetime.fromtimestamp(int(epoch), datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _operator_free_text(value, limit):
    """Free text such as a chat title or project name:  a string with no line breaks or other
    control characters, trimmed and capped at `limit`, and None when it is not a string or
    nothing is left.  Free text is never matched against a fixed shape, only made safe."""
    if not isinstance(value, str):
        return None
    text = "".join(ch for ch in value if ch.isprintable()).strip()
    if not text:
        return None
    return text[:limit]


def _operator_text(value, shape):
    """`value` when it is a string of exactly that shape, else None."""
    return value if isinstance(value, str) and shape.fullmatch(value) else None


def _operator_choice(value, allowed):
    return value if isinstance(value, str) and value in allowed else None


def _operator_int(value, low=0, high=OPERATOR_COUNT_MAX):
    """`value` when it is an int in range (never a bool, a float or a string), else None."""
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return None
    return value


def _operator_flag(value):
    return value if isinstance(value, bool) else None


def _operator_iso(value):
    """A UTC instant as the registry writes it, cut to whole seconds, else None."""
    match = OPERATOR_ISO_RE.fullmatch(value) if isinstance(value, str) else None
    return match.group(1) + "Z" if match else None


def _operator_epoch(value):
    """Seconds since 1970 as a UTC instant, else None (a bool, a string, NaN, infinity and a time
    outside 2000 to 2100 are all None)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    if not OPERATOR_EPOCH_MIN <= number <= OPERATOR_EPOCH_MAX:
        return None
    return _operator_stamp(number)


def _operator_list(value):
    return value if isinstance(value, list) else []


def _operator_dict(value):
    return value if isinstance(value, dict) else {}


def _operator_counts(value):
    """{code word: count} from a counts object: only keys shaped like a code and counts in range,
    at most OPERATOR_MAX_KEYS of them, in the order of the words."""
    kept = {}
    for key in sorted(k for k in _operator_dict(value) if _operator_text(k, OPERATOR_WORD_RE)):
        count = _operator_int(value[key])
        if count is not None and len(kept) < OPERATOR_MAX_KEYS:
            kept[key] = count
    return kept


def _operator_message_id(value):
    return _operator_int(value, 1, 10**15)


def _operator_issues(value):
    """The Linear issue ids of a session, newest first, from the registry's JSON list of
    {"id", "seen_at"}.  Anything else is no issues."""
    if not isinstance(value, str) or len(value) > 8192:
        return []
    try:
        entries = json.loads(value)
    except (ValueError, RecursionError):
        return []
    kept = []
    for entry in _operator_list(entries):
        found = _operator_text(_operator_dict(entry).get("id"), OPERATOR_ISSUE_RE)
        if found and found not in kept and len(kept) < OPERATOR_MAX_ISSUES:
            kept.append(found)
    return kept


def reduce_operator_sessions(document, now):
    """The `sessions` object of `server operator-sessions`, from what the sessions program printed.

        {"schema": 1, "generated_at": ISO, "instance": "server",
         "counts": {"active": int | null, "closed": int | null},
         "truncated": bool, "dropped": int,
         "sessions": [{"letter": "A".."ZZ" | null, "generation": int | null, "seat": name,
                       "platform": token | null, "host": "mac" | "server" | "cloud" | "aws" | null,
                       "host_code": "M" | "S" | "C" | "A" | null, "status": "active" | "closed" | null,
                       "wake": "code-supported" | "none" | "unknown" | null,
                       "registered_at": ISO | null, "last_seen_at": ISO | null,
                       "title": free text | null, "project": free text | null,
                       "issues": [issue id]}]}

    `sessions` lists the live (active) sessions, the one seen last first, at most
    OPERATOR_MAX_SESSIONS.  `last_seen_at` is the session's last turn as the registry knows it.
    `truncated` says the registry holds more live sessions than are listed, and `dropped` how
    many rows were left out because their seat was not a seat name.  Every value is matched
    against a fixed shape and is null when it does not fit, so a reader decodes each scalar as
    an optional.  Nothing here raises on a document of the wrong shape."""
    counts = {"active": None, "closed": None}
    for pair in _operator_list(document.get("counts")):
        if isinstance(pair, list) and len(pair) == 2 and pair[0] in counts:
            counts[pair[0]] = _operator_int(pair[1])
    rows = _operator_list(document.get("rows"))[:OPERATOR_MAX_SESSIONS]
    sessions = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 12:
            continue
        seat = _operator_text(row[0], OPERATOR_SEAT_RE)
        if seat is None:
            continue
        host = _operator_choice(row[2], OPERATOR_HOSTS)
        sessions.append(
            {
                "letter": _operator_text(row[7], OPERATOR_LETTER_RE),
                "generation": _operator_int(row[8], 1, 1_000_000),
                "seat": seat,
                "platform": _operator_text(row[1], OPERATOR_PLATFORM_RE),
                "host": host,
                "host_code": OPERATOR_HOSTS.get(host),
                "status": _operator_choice(row[3], OPERATOR_SESSION_STATES),
                "wake": _operator_choice(row[4], OPERATOR_WAKE_CAPABILITIES),
                "registered_at": _operator_iso(row[5]),
                "last_seen_at": _operator_iso(row[6]),
                "title": _operator_free_text(row[9], 200),
                "project": _operator_free_text(row[10], 120),
                "issues": _operator_issues(row[11]),
            }
        )
    return {
        "schema": OPERATOR_SCHEMA,
        "generated_at": _operator_stamp(now),
        "instance": OPERATOR_TARGET,
        "counts": counts,
        "truncated": counts["active"] is not None and counts["active"] > len(rows),
        "dropped": len(rows) - len(sessions),
        "sessions": sessions,
    }


def _operator_wake_row(item):
    item = _operator_dict(item)
    wake_id = _operator_text(item.get("wake_id"), OPERATOR_WAKE_ID_RE)
    if wake_id is None:
        return None
    state = _operator_text(item.get("state"), OPERATOR_WORD_RE)
    ids = [_operator_message_id(i) for i in _operator_list(item.get("trigger_ids"))]
    return {
        "wake_id": wake_id,
        "state": state,
        "at": _operator_epoch(item.get("ts")),
        # Only a wake that stopped before it ran has a fixed code as its reason.
        "reason": _operator_text(item.get("reason"), OPERATOR_WORD_RE)
        if state in OPERATOR_STOP_STATES
        else None,
        "dm": _operator_flag(item.get("dm")),
        "owner": _operator_flag(item.get("owner")),
        "catch_up": _operator_flag(item.get("catch_up")),
        # The wake's receipt outcome, as the wakes program merged it onto the row
        # (AFC-835 pass-through):  whether the router says the chat ran it, its
        # status word and when the receipt was read;  each null when unsaid.
        "delivered": _operator_flag(item.get("delivered")),
        "receipt_status": _operator_text(item.get("receipt_status"), OPERATOR_WORD_RE),
        "receipt_at": _operator_epoch(item.get("receipt_at")),
        "message_ids": [i for i in ids if i is not None][:OPERATOR_MAX_MESSAGE_IDS],
    }


def _operator_held_row(item):
    item = _operator_dict(item)
    message_id = _operator_message_id(item.get("message_id"))
    if message_id is None:
        return None
    return {
        "message_id": message_id,
        "at": _operator_epoch(item.get("at")),
        "reason": _operator_text(item.get("reason"), OPERATOR_WORD_RE),
        "dm": _operator_flag(item.get("dm")),
    }


def _operator_owner_row(item):
    item = _operator_dict(item)
    seq = _operator_int(item.get("seq"))
    if seq is None:
        return None
    return {
        "seq": seq,
        "at": _operator_epoch(item.get("ts")),
        "kind": _operator_text(item.get("kind"), OPERATOR_WORD_RE),
        "risk": _operator_text(item.get("risk"), OPERATOR_WORD_RE),
    }


def _operator_rows(items, reduce_row):
    rows = (reduce_row(item) for item in _operator_list(items)[:OPERATOR_MAX_ROWS])
    return [row for row in rows if row is not None]


def reduce_operator_wakes(document, now):
    """The `wakes` object of `server operator-wakes`, from what the wakes program printed.

        {"schema": 1, "generated_at": ISO, "instance": "server", "window_hours": 24,
         "totals": {"recent": int, "held_back": int, "held_back_lost": int, "owner_queue": int},
         "truncated": bool,
         "seats": [{"seat": name,
                    "recent": {"total": int | null, "by_state": {state: int},
                               "rows": [{"wake_id": id, "state": word | null, "at": ISO | null,
                                         "reason": code | null, "dm": bool | null,
                                         "owner": bool | null, "catch_up": bool | null,
                                         "delivered": bool | null,
                                         "receipt_status": word | null,
                                         "receipt_at": ISO | null,
                                         "message_ids": [int]}]},
                    "held_back": {"count": int | null, "lost": int | null,
                                  "reasons": {code: int},
                                  "rows": [{"message_id": int, "at": ISO | null,
                                            "reason": code | null, "dm": bool | null}]},
                    "owner_queue": {"pending": int | null,
                                    "rows": [{"seq": int, "at": ISO | null, "kind": code | null,
                                              "risk": code | null}]}}],
         "unreadable": [name]}

    `recent` is the seat's wakes of the last `window_hours` hours (its newest rows last),
    `held_back` the wakes held back now and `owner_queue` the notes waiting for the owner.  Each
    list of rows holds at most OPERATOR_MAX_ROWS;  the counts beside it are of everything.
    `totals` adds up the seats listed, so with a seat in `unreadable`, or with `truncated` (more
    seats than OPERATOR_MAX_SEATS), it is a floor and not the whole.  A row carries ids, code
    words and times only:  there is no key for a body, a title, a topic, a channel, a sender or
    a link, and a failed wake's free-text reason is never read.  Nothing here raises."""
    seats = []
    totals = {"recent": 0, "held_back": 0, "held_back_lost": 0, "owner_queue": 0}
    for entry in _operator_list(document.get("seats"))[:OPERATOR_MAX_SEATS]:
        entry = _operator_dict(entry)
        seat = _operator_text(entry.get("seat"), OPERATOR_SEAT_RE)
        if seat is None:
            continue
        recent = _operator_dict(entry.get("recent"))
        held = _operator_dict(entry.get("held_back"))
        owner = _operator_dict(entry.get("owner_queue"))
        row = {
            "seat": seat,
            "recent": {
                "total": _operator_int(recent.get("total")),
                "by_state": _operator_counts(recent.get("by_state")),
                "rows": _operator_rows(recent.get("rows"), _operator_wake_row),
            },
            "held_back": {
                "count": _operator_int(held.get("count")),
                "lost": _operator_int(held.get("lost")),
                "reasons": _operator_counts(held.get("reasons")),
                "rows": _operator_rows(held.get("rows"), _operator_held_row),
            },
            "owner_queue": {
                "pending": _operator_int(owner.get("pending")),
                "rows": _operator_rows(owner.get("rows"), _operator_owner_row),
            },
        }
        totals["recent"] += row["recent"]["total"] or 0
        totals["held_back"] += row["held_back"]["count"] or 0
        totals["held_back_lost"] += row["held_back"]["lost"] or 0
        totals["owner_queue"] += row["owner_queue"]["pending"] or 0
        seats.append(row)
    unreadable = []
    for name in _operator_list(document.get("unreadable"))[:OPERATOR_MAX_SEATS]:
        name = _operator_text(name, OPERATOR_SEAT_RE)
        if name and name not in unreadable:
            unreadable.append(name)
    seat_count = _operator_int(document.get("seat_count"))
    return {
        "schema": OPERATOR_SCHEMA,
        "generated_at": _operator_stamp(now),
        "instance": OPERATOR_TARGET,
        "window_hours": OPERATOR_WAKE_WINDOW_HOURS,
        "totals": totals,
        "truncated": seat_count is not None and seat_count > OPERATOR_MAX_SEATS,
        "seats": seats,
        "unreadable": unreadable,
    }


OPERATOR_REDUCERS = {
    "operator-sessions": reduce_operator_sessions,
    "operator-wakes": reduce_operator_wakes,
}


def operator_read(ctx, action, target, mode):
    """(the fields a `server operator-sessions` or `server operator-wakes` answer adds, the exit
    status), or Refused.

    A read:  no lock, no sudo and no audit row for a plan.  Only `--plan` and only the target
    `server` are accepted, on the server.  The container is asked once, with one constant
    program and constant places (`OPERATOR_READS`), and what it prints is reduced here before
    any of it is answered.  A store that cannot be read is `unavailable` with a reason word and
    exit status 1:  never a path, docker's text or a byte of the store."""
    _server_only(ctx)
    if mode != "plan":
        raise Refused(f"{action} only reads: pass --plan")
    if target != OPERATOR_TARGET:
        raise Refused("only the server's Operator can be read here")
    program, places, key, detail = OPERATOR_READS[action]
    document, reason = _read_container_json(
        ctx,
        [OPERATOR_PYTHON, "-I", "-c", program] + list(places),
        OPERATOR_READ_TIMEOUT,
        OPERATOR_READ_MAX_BYTES,
    )
    reduced = None
    if document is not None and "error" in document:
        # The program's own word for a store it could not read;  any other word is one answer.
        word = document.get("error")
        reason = word if word in OPERATOR_PROGRAM_WORDS else "reader_failed"
        document = None
    if document is not None:
        try:
            reduced = OPERATOR_REDUCERS[action](document, ctx.now())
        except Exception:  # noqa: BLE001 - an answer that cannot be reduced is not shown
            document, reason = None, "reader_failed"
    if document is None:
        return {
            "ok": False,
            "result": "unavailable",
            "detail": OPERATOR_UNAVAILABLE[reason],
            "errorCode": reason,
        }, 1
    return {"ok": True, "result": "planned", "detail": detail, key: reduced}, 0


def _router_seat_state(healthy, delivery, raw_reason):
    """`(installed, registry_configured, reason_word)` derived from a `/health` seat row."""
    if raw_reason == "not-installed":
        return False, None, "not_installed"
    if raw_reason.startswith("seat-not-served:"):
        return True, None, "seat_not_served"
    if raw_reason.startswith("routine-key-unavailable:"):
        return True, None, "routine_key_unavailable"
    if raw_reason == "registry-not-configured":
        return True, False, "registry_not_configured"
    if healthy is True:
        return True, True, None
    installed = True if delivery is not None else None
    reason = "other" if raw_reason else None
    return installed, None, reason


def reduce_router_health(document, now):
    """The `routerHealth` object of `server router-health`, from the router's `/health` JSON.

    {"schema": 1, "generated_at": ISO, "instance": "server",
     "healthy": bool | null,
     "counts": {"total": int, "installed": int, "not_installed": int,
                "healthy": int, "delivery_on": int, "registry_configured": int},
     "truncated": bool, "dropped": int,
     "seats": [{"seat": name, "installed": bool | null, "healthy": bool | null,
                "delivery": bool | null, "registry_configured": bool | null,
                "mac_route": code | null, "reason": code | null}]}
    """
    if not isinstance(document, dict) or not isinstance(document.get("seats"), dict):
        raise ValueError("not_json")
    raw_seats = document["seats"]
    seats = []
    dropped = 0
    counts = {
        "total": 0,
        "installed": 0,
        "not_installed": 0,
        "healthy": 0,
        "delivery_on": 0,
        "registry_configured": 0,
    }
    for seat_raw in sorted(raw_seats, key=str)[:OPERATOR_MAX_SEATS]:
        entry = raw_seats[seat_raw]
        seat = _operator_text(seat_raw, OPERATOR_SEAT_RE)
        if seat is None or not isinstance(entry, dict):
            raise ValueError("not_json")
        healthy_value = entry.get("healthy")
        delivery_value = entry.get("delivery")
        reason_value = entry.get("reason")
        if (
            healthy_value is not None
            and not isinstance(healthy_value, bool)
            or delivery_value is not None
            and not isinstance(delivery_value, bool)
            or reason_value is not None
            and not isinstance(reason_value, str)
        ):
            raise ValueError("not_json")
        healthy = _operator_flag(healthy_value)
        delivery = _operator_flag(delivery_value)
        raw_reason = reason_value if isinstance(reason_value, str) else ""
        installed, registry_configured, reason = _router_seat_state(healthy, delivery, raw_reason)
        row = {
            "seat": seat,
            "installed": installed,
            "healthy": healthy,
            "delivery": delivery,
            "registry_configured": registry_configured,
            # The Mac route token beside the state (AFC-835 pass-through):  whether a
            # Mac destination is named for this seat, never the destination itself.
            # Only the router's own two tokens may stand;  anything else (a
            # destination-shaped alias included) reads as unsaid.
            "mac_route": _operator_text(entry.get("mac_route"), OPERATOR_PLATFORM_RE)
            if entry.get("mac_route") in ("configured", "no-ssh-destination")
            else None,
            "reason": reason,
        }
        seats.append(row)
        counts["total"] += 1
        if installed is True:
            counts["installed"] += 1
        elif installed is False:
            counts["not_installed"] += 1
        if healthy is True:
            counts["healthy"] += 1
        if delivery is True:
            counts["delivery_on"] += 1
        if registry_configured is True:
            counts["registry_configured"] += 1
    return {
        "schema": OPERATOR_SCHEMA,
        "generated_at": _operator_stamp(now),
        "instance": OPERATOR_TARGET,
        "healthy": _operator_flag(document.get("healthy")),
        "counts": counts,
        "truncated": len(raw_seats) > OPERATOR_MAX_SEATS,
        "dropped": dropped,
        "seats": seats,
    }


def router_health_read(ctx, target, mode):
    """`(fields, exit_status)` of `server router-health server --plan`, or Refused."""
    _server_only(ctx)
    if mode != "plan":
        raise Refused("router-health only reads: pass --plan")
    if target != OPERATOR_TARGET:
        raise Refused("only the server's wake router can be read here")
    document, reason = ctx.router_health()
    if document is not None:
        try:
            reduced = reduce_router_health(document, ctx.now())
        except Exception:  # noqa: BLE001 - a malformed document is answered as unavailable
            document, reason = None, "not_json"
    if document is None:
        reason_code = reason if reason in ROUTER_HEALTH_UNAVAILABLE else "read_failed"
        return {
            "ok": False,
            "result": "unavailable",
            "detail": ROUTER_HEALTH_UNAVAILABLE[reason_code],
            "errorCode": reason_code,
        }, 1
    return {
        "ok": True,
        "result": "planned",
        "detail": "read-only health of the server's wake router",
        "routerHealth": reduced,
    }, 0


def test_wake_target(target):
    """The chat a `server test-wake SEAT.LETTER.GENERATION.HOST` names, or Refused.

    {"seat": name, "letter": "A".."ZZ", "generation": int, "host": "mac" | "server" | "cloud" | "aws",
     "host_code": "M" | "S" | "C" | "A"}"""
    match = TEST_WAKE_TARGET_RE.fullmatch(target) if isinstance(target, str) else None
    if match is None:
        raise Refused("the target is not SEAT.LETTER.GENERATION.HOST")
    code = match.group("host")
    host = next(name for name, letter in OPERATOR_HOSTS.items() if letter == code)
    return {
        "seat": match.group("seat"),
        "letter": match.group("letter"),
        "generation": int(match.group("generation")),
        "host": host,
        "host_code": code,
    }


def confirm_test_wake_target(ctx, chat):
    """Refused unless exactly one live chat of the letter registry is `chat`.  The registry is read
    with the same constant program and places as `server operator-sessions`, and nothing is sent to
    the router until this passes.  A registry that cannot be read refuses too:  a target that is not
    confirmed is never sent."""
    document, _reason = _read_container_json(
        ctx,
        [OPERATOR_PYTHON, "-I", "-c", OPERATOR_SESSIONS_PROGRAM, OPERATOR_REGISTRY_PATH],
        OPERATOR_READ_TIMEOUT,
        OPERATOR_READ_MAX_BYTES,
    )
    reduced = None
    if document is not None and "error" not in document:
        try:
            reduced = reduce_operator_sessions(document, ctx.now())
        except Exception:  # noqa: BLE001 - an unreadable registry confirms nothing
            reduced = None
    if reduced is None:
        raise Refused(
            TEST_WAKE_TARGET_REFUSALS["registry_unavailable"], error_code="registry_unavailable"
        )
    matches = [
        row
        for row in reduced["sessions"]
        if row["seat"] == chat["seat"]
        and row["letter"] == chat["letter"]
        and row["generation"] == chat["generation"]
        and row["host_code"] == chat["host_code"]
        and row["status"] == "active"
    ]
    if len(matches) > 1:
        raise Refused(TEST_WAKE_TARGET_REFUSALS["target_ambiguous"], error_code="target_ambiguous")
    if not matches:
        raise Refused(TEST_WAKE_TARGET_REFUSALS["target_gone"], error_code="target_gone")


def test_wake_argv(chat):
    """The one argv of a test wake:  every word a constant of this file but the checked seat and letter."""
    return [
        _docker(),
        "exec",
        "--user",
        EAVESDROPPER_USER,
        EAVESDROPPER_CONTAINER,
        TEST_WAKE_ENTRYPOINT,
        "daemon",
        TEST_WAKE_VERB,
        "--seat",
        chat["seat"],
        "--letter",
        chat["letter"],
        "--json",
    ]


def _test_wake_word(value):
    """A router word read up to its first `:`, with `-` written `_`, or None."""
    if not isinstance(value, str):
        return None
    head = value.split(":", 1)[0]
    if not TEST_WAKE_WORD_RE.fullmatch(head):
        return None
    return head.replace("-", "_")


def _test_wake_error(value):
    """The command's `error`, as one of TEST_WAKE_ERRORS's words, or None when it gave none."""
    if value is None:
        return None
    word = _test_wake_word(value) if isinstance(value, str) else None
    return word if word in TEST_WAKE_ERRORS else "not_accepted"


def _test_wake_name(chat):
    """`CLAUDE BB.2 (server)`:  the chat a test wake addresses, in words."""
    return f"{chat['seat']} {chat['letter']}.{chat['generation']} ({chat['host']})"


def reduce_test_wake(report, chat):
    """The `testWake` object of `server test-wake`, from the command's `--json` report.

    {"target": {"seat", "letter", "generation", "host"}, "mode": "dry_run",
     "passed": bool, "accepted": bool, "delivered": false, "dryRun": bool, "picked": bool,
     "wakeId": id | null, "httpStatus": int | null, "error": word | null,
     "router": {"healthy": bool | null, "delivery": bool | null, "reason": word | null},
     "answer": {"status": word | null, "pick": word | null, "pickedLetter": letters | null,
                "pickedGeneration": int | null, "host": "mac" | "server" | "cloud" | "aws" | null,
                "reason": word | null, "delivered": bool | null, "letterLive": bool | null,
                "candidates": int | null}}

    `accepted` is the router taking the dry run (an HTTP answer it gave as its own dry run);
    `delivered` is always false, because a dry run delivers nothing, whatever the router's answer
    said.  `passed` needs the router's pick to be the addressed chat itself:  its letter, its
    generation and its host.  Only booleans, counts, ids and words reach it:  never the request body,
    a topic, a session id, a thread link, a routine's host or variable names, or the router's text."""
    answer = _operator_dict(report.get("answer"))
    health = _operator_dict(report.get("router_health"))
    request = _operator_dict(report.get("request"))
    wake_id = _operator_text(answer.get("wake_id"), OPERATOR_WAKE_ID_RE) or _operator_text(
        request.get("wake_id"), OPERATOR_WAKE_ID_RE
    )
    candidates = answer.get("candidates")
    host = answer.get("host")
    status = report.get("http_status")
    dry_run = report.get("dry_run") is True
    picked = report.get("picked") is True
    picked_letter = _operator_text(answer.get("picked_letter"), OPERATOR_LETTER_RE)
    picked_generation = _operator_int(answer.get("picked_generation"), low=1, high=1_000_000)
    picked_host = host if host in OPERATOR_HOSTS else None
    exact = (
        picked_letter == chat["letter"]
        and picked_generation == chat["generation"]
        and picked_host == chat["host"]
    )
    passed = report.get("passed") is True and dry_run and picked and exact
    error = _test_wake_error(report.get("error"))
    if not passed and error is None:
        if not dry_run:
            error = "not_dry_run"
        elif not picked:
            error = "no_pick"
        elif picked_letter != chat["letter"]:
            error = "letter_not_picked"
        else:
            error = "wrong_target"
    return {
        "target": {key: chat[key] for key in ("seat", "letter", "generation", "host")},
        "mode": "dry_run",
        "passed": passed,
        "accepted": dry_run,
        "delivered": False,
        "dryRun": dry_run,
        "picked": picked,
        "wakeId": wake_id,
        "httpStatus": status if type(status) is int and 100 <= status <= 599 else None,
        "error": None if passed else error,
        "router": {
            "healthy": _operator_flag(health.get("healthy")),
            "delivery": _operator_flag(health.get("delivery")),
            "reason": _test_wake_word(health.get("reason")),
        },
        "answer": {
            "status": _test_wake_word(answer.get("status")),
            "pick": _test_wake_word(answer.get("picked")),
            "pickedLetter": picked_letter,
            "pickedGeneration": picked_generation,
            "host": picked_host,
            "reason": _test_wake_word(answer.get("reason")),
            "delivered": _operator_flag(answer.get("delivered")),
            "letterLive": _operator_flag(answer.get("letter_live")),
            "candidates": len(candidates) if isinstance(candidates, list) else None,
        },
    }


def test_wake_detail(reduced, chat):
    """One plain sentence built from the reduced answer's words only.  It never says delivered."""
    name = _test_wake_name(chat)
    answer = reduced["answer"]
    router = reduced["router"]
    delivery = {True: "on", False: "off, so a real wake would be held"}.get(
        router["delivery"], "unknown"
    )
    if reduced["passed"]:
        why = ", ".join(
            f"{label} {value}"
            for label, value in (("pick", answer["pick"]), ("reason", answer["reason"]))
            if value
        )
        return (
            f"the router accepted the dry run for {name} and picked that chat"
            + (f" ({why})" if why else "")
            + f";  a dry run delivers nothing, and router delivery for {chat['seat']} is {delivery}"
        )
    sentence = TEST_WAKE_ERRORS.get(reduced["error"], TEST_WAKE_ERRORS["not_accepted"])
    if reduced["error"] in ("no_pick", "letter_not_picked", "wrong_target"):
        picked = answer["pickedLetter"]
        if picked:
            picked += f".{answer['pickedGeneration']}" if answer["pickedGeneration"] else ""
            picked += f" ({answer['host']})" if answer["host"] else ""
            sentence += f";  it picked {picked}"
        if answer["reason"]:
            sentence += f" (reason {answer['reason']})"
    return f"{name}:  {sentence};  nothing was delivered"


def _test_wake_usage(stderr):
    """The word for a test wake the command refused as a usage error (exit 2):  its own phrases
    are only compared, never kept."""
    text = (stderr or b"")[:DOCKER_STDERR_MAX].decode("utf-8", "replace").lower()
    if "is not a loaded seat" in text:
        return "seat_not_loaded"
    if "has no routine" in text:
        return "no_routine"
    return "usage"


def run_test_wake(ctx, chat):
    """(the answer fields of a test-wake run, the exit status).  One `docker exec`, no shell, no
    sudo, the pinned docker environment, at most TEST_WAKE_MAX_BYTES of output and
    TEST_WAKE_TIMEOUT seconds;  what the command printed is reduced before any of it is answered.
    The caller has confirmed the target in the registry first (`confirm_test_wake_target`)."""
    name = _test_wake_name(chat)
    try:
        scratch = tempfile.TemporaryDirectory(prefix="fleet-ops-docker-")
    except OSError:
        scratch = None
    if scratch is None:
        status, out, err, over = 127, b"", b"", False
    else:
        with scratch as config_dir:
            status, out, err, over = ctx.reader(
                test_wake_argv(chat),
                timeout=TEST_WAKE_TIMEOUT,
                env=_docker_env(config_dir),
                max_bytes=TEST_WAKE_MAX_BYTES,
            )
    reason = None
    if over:
        reason = "too_large"
    elif status == 127:
        reason = "docker_unavailable"
    elif status == 124:
        reason = "timeout"
    elif status == 2:
        word = _test_wake_usage(err)
        return {
            "ok": False,
            "result": "failed",
            "detail": f"{name}:  {TEST_WAKE_ERRORS[word]}",
            "errorCode": word,
            "testWake": None,
        }, 1
    elif status not in (0, 1):
        reason = _docker_failure(err)
    report = None
    if reason is None:
        try:
            report = json.loads((out or b"").decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            report = None
        if not isinstance(report, dict):
            # Exit status 1 with no report is docker's own failure (a container that is not
            # running), not the command's:  its words are only compared, never kept.
            reason = "not_json" if status == 0 else _docker_failure(err)
    if reason is not None:
        return {
            "ok": False,
            "result": "failed",
            "detail": TEST_WAKE_UNAVAILABLE[reason],
            "errorCode": reason,
            "testWake": None,
        }, 1
    reduced = reduce_test_wake(report, chat)
    if reduced["passed"] and status == 0:
        return {
            "ok": True,
            "result": "done",
            "detail": test_wake_detail(reduced, chat),
            "testWake": reduced,
        }, 0
    if reduced["passed"]:
        # The report says it passed and the command's own exit status says it did not.
        reduced = dict(reduced, passed=False, error="not_accepted")
    return {
        "ok": False,
        "result": "failed",
        "detail": test_wake_detail(reduced, chat),
        "errorCode": reduced["error"],
        "testWake": reduced,
    }, 1


PAUSE_SET_BY_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")


def _pause_entry(entry):
    """One pause file entry, reduced:  whether it stops wakes only, a word for who set it, and when."""
    wakes_only = entry.get("wakes_only")
    by = entry.get("by")
    ts = entry.get("ts")
    since = None
    if isinstance(ts, (int, float)) and not isinstance(ts, bool) and 0 < ts < 1e11:
        try:
            since = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
        except (OverflowError, OSError, ValueError):
            since = None
    return {
        "wakesOnly": wakes_only if isinstance(wakes_only, bool) else None,
        # A word such as `cli`, `owner-dm` or `drain`;  an address or any other text is not kept.
        "setBy": by if isinstance(by, str) and PAUSE_SET_BY_RE.fullmatch(by) else None,
        "since": since,
    }


def reduce_pause(status):
    """The pause a status document shows:  {"all": entry | None, "seats": {SEAT: entry}}, where an
    entry is `_pause_entry`'s.  `all` is the fleet-wide pause (`*` in the pause file)."""
    raw = status.get("pause") if isinstance(status, dict) else None
    out = {"all": None, "seats": {}}
    if not isinstance(raw, dict):
        return out
    for key in sorted(k for k in raw if isinstance(k, str)):
        entry = raw[key]
        if not isinstance(entry, dict):
            continue
        if key == "*":
            out["all"] = _pause_entry(entry)
        elif PAUSE_SEAT_RE.fullmatch(key):
            # No cap:  `pause_done` decides from this map, so a dropped seat would read as lifted.
            # The status read is already bounded (EAVESDROPPER_STATUS_MAX_BYTES).
            out["seats"][key] = _pause_entry(entry)
    return out


def pause_target(ctx, target):
    """(the seat a pause verb names, or None for every seat, the status read) or Refused.

    `server` is every seat.  A seat must be one the Eavesdropper's own status lists, read here:  a
    status that cannot be read refuses, so nothing runs against a target that is not confirmed."""
    if target == OPERATOR_TARGET:
        seat = None
    elif isinstance(target, str) and PAUSE_SEAT_RE.fullmatch(target):
        seat = target
    else:
        raise Refused(PAUSE_ERRORS["seat_unknown"], error_code="seat_unknown")
    status, _reason = read_eavesdropper_status(ctx)
    if status is None:
        raise Refused(PAUSE_ERRORS["status_unavailable"], error_code="status_unavailable")
    seats = status.get("seats")
    if not isinstance(seats, dict):
        # A seat list in another shape is not an empty one:  the target cannot be confirmed.
        raise Refused(PAUSE_ERRORS["status_unavailable"], error_code="status_unavailable")
    if seat is not None and seat not in seats:
        raise Refused(PAUSE_ERRORS["seat_unknown"], error_code="seat_unknown")
    return seat, status


def pause_in_force(status):
    """The reduced pause of a status read (`reduce_pause`), or Refused when it cannot be trusted.

    The status's `pause` is the pause file as the Eavesdropper read it.  Every key must be `*` or a
    seat, every entry an object whose `wakes_only` is a boolean;  anything else is
    `pause_unreadable`, never an empty pause.  A drain marker (`defer`) on any entry is
    `drain_active`."""
    raw = status.get("pause") if isinstance(status, dict) else None
    if not isinstance(raw, dict):
        raise Refused(PAUSE_ERRORS["pause_unreadable"], error_code="pause_unreadable")
    for key, entry in raw.items():
        if not (
            isinstance(key, str)
            and (key == "*" or PAUSE_SEAT_RE.fullmatch(key))
            and isinstance(entry, dict)
            and isinstance(entry.get("wakes_only"), bool)
        ):
            raise Refused(PAUSE_ERRORS["pause_unreadable"], error_code="pause_unreadable")
    if any(entry.get("defer") for entry in raw.values()):
        raise Refused(PAUSE_ERRORS["drain_active"], error_code="drain_active")
    return reduce_pause(status)


def pause_checks(ctx, verb, target):
    """(the seat, the reduced pause in force) for a pause verb that may run now, or Refused.

    Run at plan time and again under the action lock:  the target is confirmed, the pause in force
    is read and trusted (`pause_in_force`), a resume with nothing to lift is refused, and so is a
    wakes-only pause over a full one, which `daemon pause` would loosen."""
    seat, status = pause_target(ctx, target)
    current = pause_in_force(status)
    if verb == RESUME_VERB and pause_done(RESUME_VERB, seat, current):
        raise Refused(PAUSE_ERRORS["not_paused"], error_code="not_paused")
    if verb == PAUSE_WAKES_VERB:
        held = current["all"] if seat is None else current["seats"].get(seat)
        if held is not None and held["wakesOnly"] is False:
            raise Refused(PAUSE_ERRORS["would_loosen"], error_code="would_loosen")
    return seat, current


def pause_argv(verb, seat):
    """The one argv of a pause or a resume:  every word a constant of this file but the checked seat."""
    argv = [
        _docker(),
        "exec",
        "--user",
        EAVESDROPPER_USER,
        EAVESDROPPER_CONTAINER,
        TEST_WAKE_ENTRYPOINT,
        "daemon",
        "resume" if verb == RESUME_VERB else "pause",
    ]
    if seat is not None:
        argv += ["--seat", seat]
    if verb == PAUSE_WAKES_VERB:
        argv.append("--wakes-only")
    return argv


def pause_done(verb, seat, pause):
    """Whether the reduced pause shows what the verb asked for."""
    entry = pause["all"] if seat is None else pause["seats"].get(seat)
    if verb == PAUSE_VERB:
        return entry is not None and entry["wakesOnly"] is False
    if verb == PAUSE_WAKES_VERB:
        return entry is not None and entry["wakesOnly"] is True
    if seat is None:
        return pause["all"] is None and not pause["seats"]
    return seat not in pause["seats"]


def pause_name(seat):
    return "every seat" if seat is None else seat


def pause_detail(verb, seat):
    """The plain sentence for what a pause verb does, for a plan and for its result."""
    name = pause_name(seat)
    if verb == PAUSE_VERB:
        return f"{name}:  wakes and live interrupts stop;  capture goes on, and resume lifts it"
    if verb == PAUSE_WAKES_VERB:
        return (
            f"{name}:  routine wakes stop;  live interrupts and capture go on, and resume lifts it"
        )
    if seat is None:
        return "every pause is lifted, the fleet-wide one and each seat's"
    return f"{name}'s own pause is lifted;  a fleet-wide pause, if any, stays"


def run_pause(ctx, verb, seat):
    """(the answer fields of a pause or a resume, the exit status).  One `docker exec`, no shell, no
    sudo, the pinned docker environment and a bounded run, then the Eavesdropper's status read again
    until it shows the change or PAUSE_CONFIRM_SECONDS pass.  What the command printed is not kept."""
    try:
        scratch = tempfile.TemporaryDirectory(prefix="fleet-ops-docker-")
    except OSError:
        scratch = None
    if scratch is None:
        status, err, over = 127, b"", False
    else:
        with scratch as config_dir:
            status, _out, err, over = ctx.reader(
                pause_argv(verb, seat),
                timeout=PAUSE_TIMEOUT,
                env=_docker_env(config_dir),
                max_bytes=PAUSE_MAX_BYTES,
            )
    reason = None
    if over:
        reason = "too_large"
    elif status == 127:
        reason = "docker_unavailable"
    elif status == 124:
        reason = "timeout"
    elif status == 2:
        return {
            "ok": False,
            "result": "failed",
            "detail": f"{pause_name(seat)}:  {PAUSE_ERRORS['usage']}",
            "errorCode": "usage",
            "pause": None,
        }, 1
    elif status != 0:
        reason = _docker_failure(err)
        if reason not in PAUSE_UNAVAILABLE:
            reason = "read_failed"
    # A timeout stops only the docker client, and an answer past the size bound is cut off;  in both
    # the command may have finished (or may still finish) in the container.  So the status is read
    # back before either is called anything, and a change it shows is done.
    may_have_run = ("timeout", "too_large")
    if reason is not None and reason not in may_have_run:
        return {
            "ok": False,
            "result": "failed",
            "detail": PAUSE_UNAVAILABLE[reason],
            "errorCode": reason,
            "pause": None,
        }, 1
    deadline = ctx.monotonic() + PAUSE_CONFIRM_SECONDS
    pause = None
    while True:
        document, _reason = read_eavesdropper_status(ctx)
        if document is not None:
            # The same validated read as the plan's:  a pause file in another shape is not "nothing
            # paused", so it can never confirm a resume.  A drain marker is the one readable
            # special case in the read-back:  the command has already run here, and a drain-active
            # entry is a well-formed pause the status shows, so a change it shows is done and the
            # operator never sees a refusal code word attached to a run that happened.  Drain
            # stays a refusal only in the pre-run checks (Kody, PR 2329 review round 2).
            try:
                pause = pause_in_force(document)
            except Refused as exc:
                if exc.error_code == "drain_active":
                    pause = reduce_pause(document)
                else:
                    return {
                        "ok": False,
                        "result": "unknown",
                        "detail": f"{pause_name(seat)}:  {PAUSE_ERRORS[exc.error_code]}",
                        "errorCode": exc.error_code,
                        "pause": None,
                    }, 1
            if pause_done(verb, seat, pause):
                return {
                    "ok": True,
                    "result": "done",
                    "detail": pause_detail(verb, seat),
                    "pause": pause,
                }, 0
        remaining = deadline - ctx.monotonic()
        if remaining <= 0:
            break
        ctx.sleep(min(PAUSE_CONFIRM_EVERY, remaining))
    # Neither ending knows whether the change landed:  the command may still finish in the container,
    # or the status may show it later.  So both are `unknown` (Muster's "may or may not have run"),
    # never `failed`, and the error code says which.
    if reason in may_have_run:
        return {
            "ok": False,
            "result": "unknown",
            "detail": PAUSE_UNAVAILABLE[reason],
            "errorCode": reason,
            "pause": pause,
        }, 1
    return {
        "ok": False,
        "result": "unknown",
        "detail": f"{pause_name(seat)}:  {PAUSE_ERRORS['not_confirmed']}",
        "errorCode": "not_confirmed",
        "pause": pause,
    }, 1


def _pm2_prefix(ctx):
    node = ctx.pm2_node
    if node is None:
        node = next((c for c in NODE_CANDIDATES if os.access(c, os.X_OK)), NODE_CANDIDATES[0])
    script = ctx.pm2_script
    if script is None:
        script = next((c for c in PM2_CANDIDATES if os.access(c, os.X_OK)), PM2_CANDIDATES[0])
    return [node, script]


def _pm2_record(ctx, name):
    """(status, pid) pm2 has for `name`, "missing" when it has no record, else None.

    None means pm2 could not be asked or its listing could not be read, so nothing is
    known and the caller plans the plain verb."""
    status, out = ctx.runner(
        _pm2_prefix(ctx) + ["jlist"],
        timeout=15,
        env=ctx.pm2_env(),
        want_stdout=True,
        max_bytes=1024 * 1024,
    )
    if status != 0:
        return None
    try:
        listing = json.loads((out or b"").decode("utf-8", "replace"))
    except ValueError:
        return None
    if not isinstance(listing, list):
        return None
    for row in listing:
        if not isinstance(row, dict) or row.get("name") != name:
            continue
        inner = row.get("pm2_env") if isinstance(row.get("pm2_env"), dict) else {}
        pid = row.get("pid") if isinstance(row.get("pid"), int) else inner.get("pid")
        return inner.get("status"), pid if isinstance(pid, int) else 0
    return "missing"


def pm2_commands(ctx, config, action, name):
    if not ctx.platform.startswith("darwin"):
        raise Refused("pm2 verbs run only on the Mac")
    if not PM2_RE.fullmatch(name or ""):
        raise Refused("the pm2 name is not valid")
    allowed = config["pm2"].get(name)
    if allowed is None:
        raise Refused("the pm2 application is not in the allowlist")
    if action not in allowed:
        raise Refused("that action is not allowed for this pm2 application")
    if action == "start":
        record = _pm2_record(ctx, name)
        if record == "missing":
            raise Refused(
                "pm2 no longer remembers this application and this tool does not recreate it"
            )
        if record is not None:
            status_word, pid = record
            if status_word == "online" and pid <= 0:
                return [_pm2_prefix(ctx) + ["restart", name]], "stale pm2 record, restarting it"
    return [_pm2_prefix(ctx) + [action, name]], "pm2 application"


def server_update_commands(ctx, config, name):
    _server_only(ctx)
    if not UPDATE_RE.fullmatch(name or ""):
        raise Refused("the update name is not valid")
    entry = config["updates"].get(name)
    if entry is None:
        raise Refused("the update is not in the allowlist", reason="allowlist_miss")
    before = update_unit_state(ctx, entry)
    require_update_idle(before)
    return [update_command(ctx, name, entry)], (
        "submits the update and checks a new service invocation for bounded completion"
    )


def update_command(ctx, name, entry):
    # General OS sudo access is not general app authority.  Only this immutable mapping
    # may use the existing grant; config cannot choose another privileged executable/unit.
    if entry["scope"] == "system":
        if name != "fleet-cli" or entry["unit"] != FLEET_CLI_UPDATE_UNIT:
            raise Refused(
                "this system update has no approved application route",
                error_code="update_route_unavailable",
            )
        if not os.path.isfile(UPDATE_SYSTEMCTL) or not os.access(UPDATE_SYSTEMCTL, os.X_OK):
            raise Refused(
                "the approved systemctl executable is unavailable",
                error_code="update_executable_unavailable",
            )
        argv = [UPDATE_SYSTEMCTL, "start", "--no-block", FLEET_CLI_UPDATE_UNIT]
    else:
        argv = _systemctl_argv(entry["scope"], "start", "--no-block", entry["unit"])
    if entry["scope"] == "system" and ctx.uid != 0:
        if not os.path.isfile(SUDO) or not os.access(SUDO, os.X_OK):
            raise Refused(
                "the approved authorization executable is unavailable",
                error_code="authorization_unavailable",
            )
        # Query this exact argv; never grant permission or elevate the broker itself.
        status, _ = ctx.runner(
            [SUDO, "-n", "-l", "--"] + argv,
            timeout=UPDATE_PROBE_TIMEOUT,
            env=ctx.child_env(),
        )
        if status != 0:
            raise Refused(
                "the update needs existing noninteractive permission for this exact system unit",
                error_code="authorization_unavailable",
            )
        argv = [SUDO, "-n"] + argv
    return argv


def update_unit_state(ctx, entry, timeout=UPDATE_PROBE_TIMEOUT):
    status, raw = ctx.runner(
        _systemctl_argv(
            entry["scope"],
            "show",
            entry["unit"],
            "--property=" + ",".join(UPDATE_PROPERTIES),
        ),
        timeout=timeout,
        env=ctx.child_env(),
        want_stdout=True,
        max_bytes=16 * 1024,
    )
    if status != 0:
        raise Refused("the update unit status is unavailable", error_code="unit_status_unavailable")
    state = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        key, sep, value = line.partition("=")
        if not sep or key not in UPDATE_PROPERTIES or key in state:
            raise Refused("the update unit status is invalid", error_code="unit_status_invalid")
        state[key] = value
    if state.get("LoadState") in ("not-found", "masked", "error", "bad-setting"):
        raise Refused("the update unit is missing or unavailable", error_code="unit_unavailable")
    if set(state) != set(UPDATE_PROPERTIES) or state["LoadState"] != "loaded":
        raise Refused("the update unit status is incomplete", error_code="unit_status_invalid")
    if state["Type"] != "oneshot":
        raise Refused(
            "the update unit must be a oneshot service", error_code="unit_type_unsupported"
        )
    if state["InvocationID"] and not re.fullmatch(r"[0-9a-f]{32}", state["InvocationID"]):
        raise Refused("the update invocation status is invalid", error_code="unit_status_invalid")
    for key in (
        "ExecMainCode",
        "ExecMainStatus",
        "ExecMainStartTimestampMonotonic",
        "ExecMainExitTimestampMonotonic",
    ):
        if not re.fullmatch(r"[0-9]{1,20}", state[key]):
            raise Refused("the update process status is invalid", error_code="unit_status_invalid")
        state[key] = int(state[key])
        if state[key] > UINT64_MAX:
            raise Refused("the update process status is invalid", error_code="unit_status_invalid")
    return state


def require_update_idle(state):
    if state["ActiveState"] not in ("inactive", "failed") or state["Job"]:
        raise Refused(
            "the update is already running or has a pending job", error_code="update_busy"
        )


def update_failure_code(status, output):
    """Classify bounded private stderr; none of its text reaches the receipt or audit."""
    text = output.decode("utf-8", "replace").lower()
    if status == 124:
        return "update_submit_timeout"
    if status == 127:
        return "update_executable_unavailable"
    if any(
        word in text
        for word in (
            "access denied",
            "permission denied",
            "authentication required",
            "authentication is required",
            "password is required",
            "not allowed to execute",
            "a terminal is required",
            "incorrect password",
        )
    ):
        return "authorization_unavailable"
    if "not found" in text or "does not exist" in text or "masked" in text:
        return "unit_unavailable"
    return "update_submit_failed"


def end_not_seen(status):
    """True when a child that was started has no observed end: killed at its time limit (124) or by a
    signal (a negative status, such as -9 from the memory controller).  The `--from-muster` route
    reports such a run `unknown`, never `failed`."""
    return status == 124 or status < 0


def execute_update(ctx, config, target, commands):
    entry = config["updates"][target]
    # Recheck immediately before submission, rather than trusting an earlier plan.
    before = update_unit_state(ctx, entry)
    require_update_idle(before)
    command = update_command(ctx, target, entry)
    if commands != [command]:
        raise Refused("the update execution route changed", error_code="update_route_changed")
    status, output = ctx.runner(
        command,
        timeout=UPDATE_PROBE_TIMEOUT,
        env=ctx.child_env(),
        want_stdout=True,
        max_bytes=8192,
        combine_stderr=True,
    )
    if status != 0:
        raise Failed(
            "the update submission was not confirmed",
            error_code=update_failure_code(status, output),
            timed_out=end_not_seen(status),
        )
    answer = dict(
        ok=True,
        result="submitted",
        executionState="submitted",
        verified=False,
        detail="the update was submitted; completion has not been observed",
        baselineStartMonotonic=before["ExecMainStartTimestampMonotonic"],
    )
    invocation = None
    deadline = ctx.monotonic() + UPDATE_VERIFY_SECONDS
    for attempt in range(UPDATE_POLL_ATTEMPTS):
        remaining = deadline - ctx.monotonic()
        if remaining <= 0:
            break
        if attempt:
            ctx.sleep(min(UPDATE_POLL_INTERVAL, remaining))
        remaining = deadline - ctx.monotonic()
        if remaining <= 0:
            break
        try:
            state = update_unit_state(ctx, entry, timeout=min(UPDATE_PROBE_TIMEOUT, remaining))
        except Refused:
            answer["detail"] = "the update was submitted; completion status is unavailable"
            return answer, 0
        current = state["InvocationID"]
        if not current or current == before["InvocationID"]:
            continue
        if invocation is not None and current != invocation:
            answer["detail"] = (
                "the update was submitted; another invocation replaced its completion status"
            )
            answer.pop("invocationID", None)
            answer.update(executionState="expired", errorCode="invocation_replaced")
            return answer, 0
        invocation = current
        answer, code = update_observation(state, current, before["ExecMainStartTimestampMonotonic"])
        if answer["verified"]:
            return answer, code
    return answer, 0


def update_observation(state, invocation, previous_start):
    answer = dict(
        ok=True,
        result="submitted",
        executionState="submitted",
        verified=False,
        invocationID=invocation,
        baselineStartMonotonic=previous_start,
        detail="the update invocation has not completed with a verified result",
    )
    if state["InvocationID"] != invocation:
        answer.update(
            executionState="expired",
            errorCode="invocation_not_current",
            detail="the captured update invocation is no longer current; its completion cannot be verified",
        )
        return answer, 0
    terminal = state["ActiveState"] in ("inactive", "failed") and not state["Job"]
    if not terminal:
        return answer, 0
    if state["Result"] and state["Result"] != "success":
        answer.update(
            ok=False,
            result="failed",
            executionState="failed",
            verified=True,
            errorCode="update_invocation_failed",
            detail="the captured update service invocation failed",
        )
        return answer, 1
    started = state["ExecMainStartTimestampMonotonic"]
    if (
        state["Result"] == "success"
        and state["ActiveState"] == "inactive"
        and state["ExecMainCode"] == 1
        and state["ExecMainStatus"] == 0
        and started > previous_start
        and state["ExecMainExitTimestampMonotonic"] >= started
    ):
        answer.update(
            result="done",
            executionState="completed",
            verified=True,
            detail="the captured update service invocation completed successfully",
        )
    return answer, 0


def update_status(ctx, config, target, mode):
    _server_only(ctx)
    if mode != "plan":
        raise Refused("update status is read only; pass --plan", error_code="read_only_required")
    match = UPDATE_STATUS_RE.fullmatch(target or "")
    if not match:
        raise Refused(
            "update status requires a captured fleet-cli invocation ID",
            error_code="invocation_id_invalid",
        )
    baseline = int(match.group(2))
    if baseline > UINT64_MAX:
        raise Refused("the captured update baseline is invalid", error_code="invocation_id_invalid")
    entry = config["updates"].get("fleet-cli")
    if entry != {"unit": FLEET_CLI_UPDATE_UNIT, "scope": "system"}:
        raise Refused(
            "the fleet-cli status route is unavailable", error_code="update_route_unavailable"
        )
    if captured_update_baseline(ctx, match.group(1)) != baseline:
        raise Refused(
            "the update receipt does not match its recorded baseline",
            error_code="receipt_context_mismatch",
        )
    # Never submit or query sudo on this path, and never substitute a newer ID.
    state = update_unit_state(ctx, entry)
    return update_observation(state, match.group(1), baseline)


def captured_update_baseline(ctx, invocation):
    """Read the bounded existing private audit; never trust client freshness alone.

    This is capture provenance for the restricted route, not protection against code
    already running as the server account that owns the audit.
    """
    descriptors = []
    try:
        path = Path(ctx.audit_path).absolute()
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open("/", directory_flags)
        descriptors.append(parent)
        for component in path.parts[1:-1]:
            parent = os.open(component, directory_flags, dir_fd=parent)
            descriptors.append(parent)
            info = os.fstat(parent)
            sticky_root = info.st_uid == 0 and info.st_mode & stat.S_ISVTX
            if info.st_uid not in (0, ctx.uid) or (info.st_mode & 0o022 and not sticky_root):
                raise OSError("unsafe audit directory")
        fd = os.open(
            path.name,
            os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,
            dir_fd=parent,
        )
        descriptors.append(fd)
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != ctx.uid
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise OSError("unsafe audit file")
        offset = max(0, info.st_size - AUDIT_CONTEXT_MAX_BYTES)
        os.lseek(fd, offset, os.SEEK_SET)
        remaining = min(info.st_size, AUDIT_CONTEXT_MAX_BYTES)
        chunks = []
        while remaining:
            chunk = os.read(fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if offset:
            data = data.partition(b"\n")[2]
        lines = data.decode("utf-8").splitlines()
        for line in reversed(lines):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("invocationID") != invocation:
                continue
            baseline = row.get("baselineStartMonotonic")
            if (
                row.get("host") == "server"
                and row.get("verb") == "server update"
                and row.get("target") == "fleet-cli"
                and (
                    row.get("route") in MUSTER_UPDATE_ROUTES
                    # A `--from-muster` run keeps the update route in `updateRoute`.
                    or (
                        row.get("route") == MUSTER_ROUTE
                        and row.get("via") == MUSTER_VIA
                        and row.get("updateRoute") in MUSTER_UPDATE_ROUTES
                    )
                )
                and row.get("result") in ("submitted", "done", "failed")
                and type(baseline) is int
                and 0 <= baseline <= UINT64_MAX
            ):
                return baseline
            break
    except (OSError, ValueError, UnicodeError, RecursionError):
        pass
    finally:
        for fd in reversed(descriptors):
            try:
                os.close(fd)
            except OSError:
                pass
    raise Refused(
        "the captured update receipt context is unavailable",
        error_code="receipt_context_unavailable",
    )


def unit_status(ctx, config, target, mode):
    """The answer fields of `server unit-status UNIT --plan`, or Refused.

    A read of one unit the allowlist lists (an entry of `units` or of `watch`, in the scope that
    entry names) with one fixed `systemctl [--user] show`: no sudo, the pinned child environment, a
    bounded capture and a time limit.  Nothing is changed, so there is no lock and no audit row for a
    plan, and `--yes` is refused.  Every value in the answer is a short token matched against a
    pattern, an ISO-8601 UTC time or null, and nothing of systemd's own text is passed on: what
    this reader does not accept is refused with a fixed `errorCode`, as `update-status` does."""
    _server_only(ctx)
    if mode != "plan":
        raise Refused("unit status is read only; pass --plan", error_code="read_only_required")
    if not UNIT_RE.fullmatch(target or ""):
        raise Refused("the unit is not a valid unit name")
    entry = config["units"].get(target)
    if entry is None:
        entry = config["watch"].get(target)
    if entry is None:
        raise Refused("the unit is not in the allowlist", reason="allowlist_miss")
    timer = target.endswith(".timer")
    properties = UNIT_STATUS_TIMER_PROPERTIES if timer else UNIT_STATUS_SERVICE_PROPERTIES
    status, raw = ctx.runner(
        _systemctl_argv(
            entry["scope"],
            "show",
            "--timestamp=unix",
            "--property=" + ",".join(properties),
            target,
        ),
        timeout=UNIT_STATUS_TIMEOUT,
        env=ctx.child_env(),
        want_stdout=True,
        # One byte more than the limit, so that an answer past it is seen to be past it.
        max_bytes=UNIT_STATUS_MAX_BYTES + 1,
    )
    if status != 0:
        raise Refused("the unit status is unavailable", error_code="unit_status_unavailable")
    state = unit_status_state(raw or b"", properties)
    # `lastExitAt` is when the main process last exited, and systemd clears it when that process runs
    # again: it is null for a timer (no main process) and for any service that is running now, so
    # always for a long-running one such as docker.service.
    answer = dict(
        ok=True,
        result="planned",
        detail="read-only status of a listed unit",
        unit=target,
        scope=entry["scope"],
        activeState=state["ActiveState"],
        subState=state["SubState"],
        unitResult=state["Result"] or None,
        lastExitAt=None if timer else unit_status_time(state["ExecMainExitTimestamp"]),
    )
    if timer:
        # Only a timer has these two: when it fires next (null for a timer that runs by a monotonic
        # clock) and when it last fired its job (null when systemd has none).
        answer["nextElapseAt"] = unit_status_time(state["NextElapseUSecRealtime"])
        answer["lastTriggerAt"] = unit_status_time(state["LastTriggerUSec"])
    answer["checkedAt"] = datetime.datetime.fromtimestamp(
        ctx.now(), datetime.timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    return answer


def unit_status_state(raw, properties):
    """{property: value} from the bytes of one `systemctl show`, or Refused with a fixed code.

    Strict: one `KEY=VALUE` line per asked property, in any order, newline separated, ASCII only, no
    other key, no repeated key, no blank line, at most UNIT_STATUS_MAX_BYTES.  A unit that is not there
    (`not-found`, `masked`...) is `unit_unavailable`, any other load state than `loaded` and every
    other departure from the shape is `unit_status_invalid`."""

    def invalid():
        return Refused("the unit status is invalid", error_code="unit_status_invalid")

    if len(raw) > UNIT_STATUS_MAX_BYTES:
        raise invalid()
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        raise invalid() from None
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    state = {}
    for line in lines:
        key, sep, value = line.partition("=")
        if not sep or key not in properties or key in state:
            raise invalid()
        state[key] = value
    if state.get("LoadState") in UNIT_NOT_LOADED:
        raise Refused("the unit is missing or unavailable", error_code="unit_unavailable")
    if set(state) != set(properties) or state["LoadState"] != "loaded":
        raise invalid()
    for key in ("ActiveState", "SubState"):
        if not UNIT_STATE_RE.fullmatch(state[key]):
            raise invalid()
    # A unit that has no result yet says so with an empty one.
    if state["Result"] and not UNIT_STATE_RE.fullmatch(state["Result"]):
        raise invalid()
    return state


def unit_status_time(value):
    """ISO-8601 UTC (`2026-11-08T05:15:00Z`) for a `--timestamp=unix` value (`@1794127500`), None for
    one that says never (empty, `n/a`, `0` or `@0`), and Refused for anything else."""
    if value in UNIT_TIME_UNSET:
        return None
    match = UNIT_TIME_RE.fullmatch(value)
    if match is None:
        raise Refused("the unit status is invalid", error_code="unit_status_invalid")
    seconds = int(match.group(1))
    if seconds == 0:
        return None
    try:
        moment = datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc)
    except (OverflowError, OSError, ValueError):
        raise Refused("the unit status is invalid", error_code="unit_status_invalid") from None
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _server_only(ctx):
    if not ctx.platform.startswith("linux"):
        raise Refused("server verbs run only on the server")


def coolify_resource(ctx, uuid):
    """The Coolify row in the latest server-status.json whose uuid is `uuid`, or Refused.

    The report must be a private regular file of ours, written by fleet-server-status, and
    no older than STATUS_MAX_AGE_SECONDS."""
    path = ctx.status_path
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        raise Refused("there is no server status report", reason="report_stale") from None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != ctx.uid
            or info.st_mode & 0o022
            or info.st_size > STATUS_MAX_BYTES
        ):
            raise Refused(
                "the server status report is not a private regular file", reason="report_stale"
            )
        with os.fdopen(fd, "rb", closefd=False) as handle:
            raw = handle.read(STATUS_MAX_BYTES + 1)
    finally:
        os.close(fd)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise Refused("the server status report is not JSON", reason="report_stale") from None
    if not isinstance(doc, dict) or doc.get("tool") != "fleet-server-status":
        raise Refused(
            "the server status report is not from fleet-server-status", reason="report_stale"
        )
    generated = _parse_time(doc.get("generatedAt"))
    if generated is None or ctx.now() - generated > STATUS_MAX_AGE_SECONDS:
        raise Refused("the server status report is stale", reason="report_stale")
    for row in doc.get("coolify") or []:
        if isinstance(row, dict) and row.get("uuid") == uuid:
            refusal = redeploy_refusal(row)
            if refusal:
                raise Refused(refusal, reason="report_stale")
            return row
    raise Refused("the uuid is not in the latest server status report", reason="report_stale")


def redeploy_refusal(row):
    """Why the first report row with a uuid cannot be redeployed, or None when it can."""
    if row.get("type") not in REDEPLOYABLE_TYPES:
        return "only a Coolify application can be redeployed"
    if not uuid_from_label(row):
        return "the report has no Coolify uuid for that resource"
    # The collector puts live rows first, so a first row that is not live says that
    # nothing with this uuid is on the host now.
    if row.get("status") in ("absent", "unknown"):
        return "that application is not running on the server"
    return None


def uuid_from_label(row):
    """True only when the row's `uuid` came from a Coolify uuid label.

    With no uuid label, fleet-server-status puts the resource name (or the container name)
    in `uuid`, and may add `" (service)"` to `name`.  A row that says where its uuid came
    from (`uuidSource`) is believed only when it says `label`; otherwise a uuid that is the
    row's own name is taken for a name."""
    source = row.get("uuidSource")
    if source is not None:
        return source == "label"
    uuid, name = row.get("uuid"), row.get("name")
    if not isinstance(uuid, str) or not isinstance(name, str):
        return False
    return name != uuid and not name.startswith(uuid + " (")


def _parse_time(text):
    if not isinstance(text, str):
        return None
    try:
        moment = datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return moment.replace(tzinfo=datetime.timezone.utc).timestamp()


def coolify_base(ctx):
    """The Coolify origin the token is sent to.  It is always on this host:  the variable
    may change the scheme or the port, never the host, so no environment can carry the
    token to another machine."""
    base = (ctx.environ.get("COOLIFY_BASE_URL") or COOLIFY_DEFAULT_BASE).strip().rstrip("/")
    # The path is appended to the base as text, so an empty query or fragment (`?`, `#`)
    # or empty userinfo (`@`) would move it; none of them belongs in an origin.
    if any(c in base for c in "@?#"):
        raise Refused("COOLIFY_BASE_URL must be a loopback origin")
    try:
        parts = urllib.parse.urlsplit(base)
        parts.port
    except ValueError:
        raise Refused("COOLIFY_BASE_URL must be a loopback origin") from None
    if (
        parts.scheme not in ("http", "https")
        or parts.hostname not in ("127.0.0.1", "localhost", "::1")
        or parts.path
    ):
        raise Refused("COOLIFY_BASE_URL must be a loopback origin")
    return base


def _load_infisical_reader(ctx):
    """Load only the checked adjacent canonical source, never an import-cache substitute."""
    source = _read_module_source(ctx, (INFISICAL_READER_NAME,), INFISICAL_READER_MAX_BYTES)
    module = None
    if source is not None:
        try:
            path = str(HELPER_DIR / INFISICAL_READER_NAME)
            code = compile(source, path, "exec", dont_inherit=True)
            module = types.ModuleType("_fleet_ops_control_infisical")
            # The canonical bounded reader launches this exact sibling in Python's isolated mode.
            module.__file__ = path
            exec(code, module.__dict__)  # noqa: S102 - the bytes were just judged trusted
        except (Exception, SystemExit):  # noqa: BLE001 - unusable code has one fixed answer
            module = None
    if module is None or not all(
        callable(getattr(module, name, None))
        for name in ("bounded_fetch_project", "infisical_project_id", "fetch_verified")
    ):
        raise Failed("fleet_infisical.py is not available")
    return module


def read_coolify_token(ctx):
    """The Coolify API token, through this service's own scoped token, into memory only.

    The token's grant names exactly the /coolify-deploy-only-token folder, and the shared
    client checks the answer's own provenance before the value is used.  No child process
    starts and no other credential source is consulted.  Raises Failed."""
    token = scoped_token(ctx)
    if not token:
        raise Failed(
            "the Coolify token is missing: set FLEET_OPS_CONTROL_INFISICAL_TOKEN "
            "in the process environment or in $HOME/.config/fleet-tools/ops-control.env"
        )
    client = _load_infisical_reader(ctx)
    env = {
        key: value
        for key, value in ctx.environ.items()
        if key not in SHARED_AUTH_ENV_NAMES and key != SCOPED_TOKEN_NAME
    }
    env["HOME"] = str(ctx.home)
    env[client.ENV_READ_PATHS] = COOLIFY_TOKEN_PATH
    try:
        value = client.fetch_verified(
            COOLIFY_TOKEN_NAME, COOLIFY_TOKEN_PATH, env, token=token, timeout=SECRET_TIMEOUT
        )
    except TimeoutError:
        # A hung read is a timeout,  not an absent token:  it keeps its own signal so
        # the caller can retry instead of treating the credential as broken.  The read
        # itself was never sent,  so this is not an unknown end:  nothing was started.
        raise Failed(
            "the Infisical read of the Coolify token timed out", error_code="timeout"
        ) from None
    except Exception as exc:  # noqa: BLE001 - provider/source text and values never become diagnostics
        # A read failure cannot have sent a mutating Coolify request.  Keep timed_out=False.
        raise Failed(_infisical_coolify_read_reason(exc)) from None
    if not value or any(c.isspace() or ord(c) < 33 for c in value):
        raise Failed(
            f"the Infisical read returned no usable {COOLIFY_TOKEN_NAME}; "
            f"check the secret name and the {COOLIFY_TOKEN_PATH} folder grant"
        )
    return value


def _infisical_coolify_read_reason(exc: BaseException) -> str:
    """Allow-listed reason only; never the provider's raw message."""
    # The shared client's `SecretsError.code` is the process exit code (default 4),  not an
    # HTTP status;  the provider's own status is `provider_status`.  The exit code is read
    # last and only as a status,  so a 403 refusal is never masked by it.
    status = None
    for attribute in ("provider_status", "status", "status_code", "code"):
        value = getattr(exc, attribute, None)
        if type(value) is int and 100 <= value <= 599:
            status = value
            break
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    if status == 403 or "403" in text or "scope" in text or "folder" in text or "grant" in text:
        return (
            "the Infisical reader refused the token (scope or 403); issue a "
            "token for /coolify-deploy-only-token and write it to ops-control.env"
        )
    if "timeout" in name or "timeout" in text:
        return "the Infisical read of the Coolify token timed out"
    return (
        "the Infisical read of the Coolify token failed; check "
        "FLEET_OPS_CONTROL_INFISICAL_TOKEN and the folder grant"
    )


def scoped_token(ctx):
    """This service's own scoped Infisical token, from its credential file or the process.  Raises Failed.

    The private file supplies only this caller's scoped read-only service token.  It is mapped
    as the bearer of one request, never put in an argv or in a service-control
    child.  Inherited shared token and machine-identity bindings are discarded."""
    env = dict(ctx.environ)
    process_token = env.pop(SCOPED_TOKEN_NAME, "")
    for name in SHARED_AUTH_ENV_NAMES:
        env.pop(name, None)
    try:
        fd = os.open(str(ctx.credentials_path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        value = process_token
        if value:
            if (
                not value.startswith("st.")
                or not 20 <= len(value) <= 2048
                or any(c.isspace() for c in value)
            ):
                raise Failed("the scoped Infisical token is malformed")
        return value
    except OSError:
        raise Failed("the Infisical credential file cannot be read") from None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != ctx.uid
            or info.st_mode & 0o077
            or info.st_size > CREDENTIALS_MAX_BYTES
        ):
            raise Failed("the Infisical credential file is not private")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            raw = handle.read(CREDENTIALS_MAX_BYTES + 1)
    finally:
        os.close(fd)
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise Failed("the Infisical credential file is malformed") from None
    values = {}
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if (
            not sep
            or name not in CREDENTIAL_NAMES
            or name in values
            or not value
            or any(c.isspace() or ord(c) < 33 or c in "\"'" for c in value)
        ):
            raise Failed("the Infisical credential file is malformed")
        values[name] = value
    if SCOPED_TOKEN_NAME not in values:
        raise Failed("the Infisical credential file is malformed")
    token = values.get(SCOPED_TOKEN_NAME)
    if token and (
        not token.startswith("st.")
        or not 20 <= len(token) <= 2048
        or any(c.isspace() for c in token)
    ):
        raise Failed("the Infisical credential file is malformed")
    return token


def _is_http_status(status) -> bool:
    """True for an HTTP status:  an int,  or an int subclass such as `http.HTTPStatus`."""
    return isinstance(status, int) and not isinstance(status, bool)


def _coolify_http_failure(status) -> str:
    """Coolify's own answer when it refuses the deploy token, with the remedy it needs."""
    if not _is_http_status(status) or not status:
        # Anything that is not an HTTP status is no answer at all.
        return "Coolify did not answer"
    # An int subclass such as `http.HTTPStatus` renders as its member name,  so the
    # message carries the number an operator greps for.
    code = int(status)
    if code in (401, 403):
        return (
            f"Coolify refused the {COOLIFY_TOKEN_NAME} token (HTTP {code}); "
            f"rotate it in the {COOLIFY_TOKEN_PATH} folder"
        )
    if code in (408, 429):
        return f"Coolify answered a retryable HTTP {code}; the deploy may be retried"
    return f"Coolify answered HTTP {code}"


def _coolify_failed(status) -> Failed:
    """The failure one Coolify answer means, with the retryable and the unknown apart.

    A transient answer (408, 429) refused or timed out the request before Coolify
    applied it,  so the run is retryable and not terminal.  A server error may follow a
    deploy that was already applied,  so the action had begun or may have,  and that is
    `unknown`,  never `failed` (server-route-spec section 13)."""
    if _is_http_status(status) and status in (408, 429):
        return Failed(_coolify_http_failure(status), error_code="retryable")
    return Failed(
        _coolify_http_failure(status),
        timed_out=bool(getattr(status, "sent", False))
        or (_is_http_status(status) and 500 <= status < 600),
    )


def _botfleet_vm_failed(status) -> Failed:
    if _is_http_status(status) and status in (408, 429, 409):
        return Failed(f"BotFleet VM control returned HTTP {status}", error_code="retryable")
    if _is_http_status(status) and 400 <= status < 500:
        return Failed(f"BotFleet refused the VM action (HTTP {status})")
    if _is_http_status(status):
        return Failed(f"BotFleet VM control returned HTTP {status}", timed_out=500 <= status < 600)
    return Failed(
        "BotFleet VM control did not answer",
        timed_out=bool(getattr(status, "sent", False)),
    )


def check_token(ctx):
    """(answer, exit status) for `--check-token`: read the token as a redeploy would, then
    ask Coolify whether it accepts that token for a deploy.  The probe names the nil
    uuid, which matches no resource, so nothing is deployed and the token is not shown."""
    answer = _refusal("")
    answer["verb"] = "check-token"
    try:
        _server_only(ctx)
        base = coolify_base(ctx)
        coolify_token = read_coolify_token(ctx)
        try:
            status, body = ctx.http_post(
                base + (COOLIFY_DEPLOY_PATH % COOLIFY_CHECK_UUID),
                {"Authorization": "Bearer " + coolify_token, "Accept": "application/json"},
            )
        finally:
            coolify_token = ""
        # The nil uuid names no resource, so a route that answers it proves the token is
        # accepted for a deploy.  A not-found from another cause (a route that moved, a
        # proxy) answers differently, and only Coolify's own answer counts as accepted.
        accepted = status == 200 or (
            status == 404 and isinstance(body, str) and COOLIFY_NO_RESOURCE in body
        )
        if not accepted:
            raise _coolify_failed(status)
    except Refused as exc:
        answer.update(detail=str(exc))
        return answer, 2
    except Failed as exc:
        answer.update(result="failed", detail=str(exc))
        if exc.error_code:
            answer["errorCode"] = exc.error_code
        return answer, 1
    answer.update(ok=True, result="done", detail="the Coolify token is available and accepted")
    return answer, 0


# MARK: - The verbs


def plan_request(ctx, config, scope, action, target):
    """(commands, note, audit target) for one request, or Refused."""
    if scope == "mac":
        if action not in ACTIONS:
            raise Refused("unknown mac verb")
        commands, note = mac_commands(ctx, config, action, target)
        return commands, note, target
    if scope == "pm2":
        if action not in ACTIONS:
            raise Refused("unknown pm2 verb")
        commands, note = pm2_commands(ctx, config, action, target)
        return commands, note, target
    if scope != "server":
        raise Refused("unknown verb")
    if action in ACTIONS:
        commands, note = server_unit_commands(ctx, config, action, target)
        return commands, note, target
    if action == "logs":
        commands, note = server_logs_commands(ctx, config, target)
        return commands, note, target
    if action == "update":
        commands, note = server_update_commands(ctx, config, target)
        return commands, note, target
    if action == "redeploy":
        _server_only(ctx)
        if not config["redeploy"]:
            raise Refused("redeploy is not allowed", reason="allowlist_miss")
        if not UUID_RE.fullmatch(target or ""):
            raise Refused("the uuid is not valid")
        row = coolify_resource(ctx, target)
        query = urllib.parse.urlencode({"uuid": target})
        name = row.get("name") if isinstance(row.get("name"), str) else COOLIFY_AUDIT_TARGET
        # A redeploy covers the whole application, so the audit names it and not one service.
        service = row.get("service")
        if isinstance(service, str) and name.endswith(f" ({service})"):
            name = name[: -len(f" ({service})")]
        return [["coolify", "POST", f"/api/v1/deploy?{query}"]], "redeploy", name[:120]
    if action in VM_ACTIONS:
        _server_only(ctx)
        vm = config.get("botfleetVm")
        if not vm or target != vm["target"] or action not in vm["actions"]:
            raise Refused(
                "that BotFleet VM action is not in the allowlist", reason="allowlist_miss"
            )
        endpoint = BOTFLEET_VM_ENDPOINTS[action]
        url = f"http://127.0.0.1:{vm['port']}{endpoint}"
        return [["botfleet-vm", "POST", url]], action, VM_AUDIT_TARGET
    raise Refused("unknown server verb")


def execute(ctx, scope, action, target, commands):
    """Run the planned commands in order; the first failure stops the rest.  Returns detail."""
    if scope == "server" and action in VM_ACTIONS:
        url = commands[0][2]
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "http" or parts.hostname != "127.0.0.1":
            raise Refused("BotFleet VM control URL must target loopback")
        status, _body = ctx.http_post_json(
            url,
            {"Content-Type": "application/json", "Accept": "application/json"},
            b"{}",
            BOTFLEET_VM_TIMEOUT,
        )
        if not _is_http_status(status) or not (200 <= status < 300):
            raise _botfleet_vm_failed(status)
        verb_word = action.removeprefix("vm-")
        return f"BotFleet VM {verb_word} completed (HTTP {status})"
    if scope == "server" and action == "redeploy":
        base = coolify_base(ctx)
        coolify_token = read_coolify_token(ctx)
        try:
            status, _body = ctx.http_post(
                base + commands[0][2],
                {"Authorization": "Bearer " + coolify_token, "Accept": "application/json"},
            )
        finally:
            coolify_token = ""
        if not 200 <= status < 300:
            # The redeploy is a POST, so a server error can follow a deploy that was already
            # applied:  the action had begun or may have, and the route reports it `unknown`,
            # never `failed` (server-route-spec section 13).  A 4xx refused the request before
            # anything began.
            raise _coolify_failed(status)
        return f"Coolify accepted the redeploy (HTTP {status})"
    env = ctx.pm2_env() if scope == "pm2" else ctx.child_env()
    finished = 0
    for argv in commands:
        status, _ = ctx.runner(argv, timeout=COMMAND_TIMEOUT, env=env)
        if status != 0:
            verb = next((a for a in argv[1:] if not a.startswith("-") and "/" not in a), action)
            raise Failed(
                f"{os.path.basename(argv[0])} {verb} exited {status}",
                completed=finished,
                timed_out=end_not_seen(status),
            )
        finished += 1
    return "done" if commands else "nothing to do"


@contextlib.contextmanager
def action_lock(ctx):
    """Hold the one `--yes` lock on this machine, or refuse at once.

    A second caller, such as a second Muster or a shell, gets a fixed refusal instead of
    racing the first one on the same unit.  The lock is released when the process exits,
    however it exits."""
    directory = ctx.home / ".local" / "state" / "fleet-tools"
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        info = directory.lstat()
        fd = os.open(
            directory / "ops-control.lock",
            os.O_RDWR | os.O_CREAT | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
    except OSError:
        raise Refused(
            "the action lock is unavailable", error_code="action_lock_unavailable"
        ) from None
    try:
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise Refused(
                "the action lock directory is untrusted", error_code="action_lock_unavailable"
            )
        lock_info = os.fstat(fd)
        if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != os.getuid():
            raise Refused("the action lock is untrusted", error_code="action_lock_unavailable")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused(
                "another action is still running on this machine", error_code="action_busy"
            ) from None
        yield
    finally:
        os.close(fd)


def execute_logs(ctx, commands):
    """(detail, text, line count) for a logs `--yes`.  The journal text goes to the
    answer only; the detail and the audit carry the count and nothing else."""
    argv = commands[0]
    status, out = ctx.runner(
        argv,
        timeout=COMMAND_TIMEOUT,
        env=ctx.child_env(),
        want_stdout=True,
        max_bytes=LOG_MAX_BYTES * 4,
    )
    if status != 0:
        raise Failed(f"journalctl exited {status}", timed_out=end_not_seen(status))
    text, lines = truncate_logs(out or b"")
    return f"{lines} journal lines", text, lines


def audit(
    ctx,
    scope,
    action,
    target,
    result,
    lines=None,
    route=None,
    invocation_id=None,
    verified=None,
    baseline=None,
    row_id=None,
    extra=None,
):
    """One JSON line, 0600, appended.  Never command output, never a uuid or a hostname.
    A finished logs run adds its line count and nothing of the text.

    `extra` is the `--from-muster` route's own fields (server-route-spec section 14): only the names
    in MUSTER_AUDIT_NAMES, each a short plain word or null.  The row's `route` is then `from-muster`,
    and the update route, if any, moves to `updateRoute`."""
    row = {
        "time": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "host": "mac" if ctx.platform.startswith("darwin") else "server",
        "verb": f"{scope} {action}",
        "target": target,
        "result": result,
    }
    # A short id the caller's own log can store, so the two rows of one action link up.
    # The function answers True only when the row was written.
    if isinstance(row_id, str) and re.fullmatch(r"[0-9a-f]{12}", row_id):
        row["id"] = row_id
    if lines is not None:
        row["lines"] = lines
    if route in MUSTER_UPDATE_ROUTES:
        row["updateRoute" if isinstance(extra, dict) else "route"] = route
    if isinstance(invocation_id, str) and re.fullmatch(r"[0-9a-f]{32}", invocation_id):
        row["invocationID"] = invocation_id
    if isinstance(verified, bool):
        row["verified"] = verified
    if type(baseline) is int and 0 <= baseline <= UINT64_MAX:
        row["baselineStartMonotonic"] = baseline
    if isinstance(extra, dict):
        for name in MUSTER_AUDIT_NAMES:
            value = extra.get(name)
            if name in extra and (value is None or MUSTER_AUDIT_VALUE_RE.fullmatch(str(value))):
                row[name] = value
    path = ctx.audit_path
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(
            str(path),
            os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
    except OSError:
        return False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != ctx.uid:
            return False
        os.fchmod(fd, 0o600)
        os.write(fd, (json.dumps(row, sort_keys=True) + "\n").encode("utf-8"))
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def plan_object(scope, action, target, commands, audit_target):
    """The canonical plan object of `fleet-ops-plan/1` (server-route-spec section 13).

    The one shape both the signed plan and the approval's hash are made from."""
    return {
        "contract": "fleet-ops-plan/1",
        "scope": scope,
        "action": action,
        "target": target,
        "commands": commands,
        "auditTarget": printable_ascii(audit_target),
    }


def printable_ascii(text):
    """`text` with each code point outside 0x20 to 0x7E replaced by one `?` (no run collapsed, nothing
    trimmed), so that a plan's bytes are always canonical.  The audit keeps the real name; only the
    plan the phone reads and hashes is changed, and only the `--from-muster` route builds it."""
    return "".join(char if 0x20 <= ord(char) <= 0x7E else "?" for char in str(text))


def muster_audit_extra(approval):
    """The route's audit fields from a verified approval dict, or None when any is missing."""
    if not isinstance(approval, dict):
        return None
    extra = {"route": MUSTER_ROUTE, "via": MUSTER_VIA}
    for name in ("jobId", "deviceId", "approvalNonce", "planSHA256"):
        value = approval.get(name)
        if not isinstance(value, str) or not MUSTER_AUDIT_VALUE_RE.fullmatch(value):
            return None
        extra[name] = value
    if not re.fullmatch(r"[0-9a-f]{64}", extra["planSHA256"]):
        return None
    return extra


def muster_refusal_code(answer):
    """`plan_mismatch` when a refused `--yes` run was refused for that, else None.

    It is the only refusal the route keeps after the nonce is spent; any other is a failed run."""
    return "plan_mismatch" if answer.get("errorCode") == "plan_mismatch" else None


def redeploy_audit_target(scope, action, target, audit_target):
    """What the audit names a redeploy: the application's name once the planner knew it, else
    `coolify resource`, and never the uuid.  Every other verb keeps its own target."""
    if scope == "server" and action == "redeploy":
        # A name that is missing, equal to the uuid or blank (empty or only whitespace, which is what a
        # service-only name is once its service is taken off) is not a name: it is the placeholder too.
        if audit_target is None or audit_target == target or not audit_target.strip():
            return COOLIFY_AUDIT_TARGET
    return target if audit_target is None else audit_target


def check_approved_plan(approval, plan_bytes, plan):
    """Refuse unless `plan` hashes to the approval's `planSHA256`.  Nothing has run yet."""
    try:
        digest = hashlib.sha256(plan_bytes(plan)).hexdigest()
    except ValueError:
        raise Refused("the plan cannot be written canonically", error_code="plan_refused") from None
    if not hmac.compare_digest(digest, approval["planSHA256"]):
        raise Refused(
            "the approved plan is not the plan this request would run", error_code="plan_mismatch"
        )


def handle(
    ctx,
    scope,
    action,
    target,
    mode,
    *,
    require_approval=False,
    approval=None,
    lock_held=False,
    plan_bytes=None,
    reason_out=None,
):
    """The whole request: the JSON answer and the exit status.  `mode` is plan, yes or None."""
    answer = {
        "ok": False,
        "verb": f"{scope} {action}",
        "target": target,
        "commands": [],
        "result": "refused",
        "detail": "",
    }
    # The keyword arguments belong to the `--from-muster` route (server-route-spec section 12) and
    # change nothing for a caller that does not pass them.  `require_approval` is its fail-closed
    # switch: a run (`--yes`) then needs a verified `approval` dict and `plan_bytes`, the canonical
    # bytes function, and the plan built below must hash to the approval's `planSHA256` before
    # anything runs.  `lock_held` says the caller already holds the one action lock (and a logs run
    # then takes it too, as the route requires).  Every audit row carries the route's fields.
    audit_target = target
    log_lines = None
    extra = None
    try:
        if mode not in ("plan", "yes"):
            raise Refused("pass --plan to see the commands or --yes to run them")
        if require_approval and mode == "yes":
            extra = muster_audit_extra(approval)
            if extra is None or scope != "server" or not callable(plan_bytes):
                extra = None
                raise Refused("a verified approval is required", error_code="approval_required")
        config = load_config(ctx.config_path)
        if scope == "server" and action == "update-status":
            receipt, code = update_status(ctx, config, target, mode)
            answer.update(receipt)
            return answer, code
        if scope == "server" and action == "unit-status":
            # A read of one listed unit's state: no lock, no sudo and no audit row for a plan.  Only
            # `--plan` is accepted, and a refused `--yes` is audited like every refused `--yes`.
            answer.update(unit_status(ctx, config, target, mode))
            return answer, 0
        if scope == "server" and action == "seat-inventory":
            # A read of names and counts under this account's home, so it takes no lock, asks
            # for no sudo and writes no audit row.  Only `--plan` is accepted:  there is
            # nothing to confirm and nothing to run.
            # Like every server verb, it runs on the server only:  off it the module would read
            # another machine's home and still label the answer as the server's.
            _server_only(ctx)
            if mode != "plan":
                raise Refused("seat-inventory only reads:  pass --plan")
            # -I omits the script directory. Only this reviewed sibling directory is
            # added; neither the request nor the environment selects an import path.
            scripts = str(Path(__file__).resolve().parent)
            if scripts not in sys.path:
                sys.path.insert(0, scripts)
            import fleet_seat_inventory

            if not fleet_seat_inventory.PLATFORM_RE.fullmatch(target or "") or (
                target not in fleet_seat_inventory.PLATFORMS
            ):
                raise Refused("that platform has no seat inventory")
            document = fleet_seat_inventory.inventory(target, str(ctx.home), host="server")
            answer.update(
                ok=True,
                result="planned",
                detail="read-only inventory of what the platform has installed",
                inventory=document,
            )
            return answer, 0
        if scope == "server" and action == "eavesdropper-status":
            # A read of the server eavesdropper's own status document, reduced to names, counts,
            # tokens and times.  Like seat-inventory it takes no lock, asks for no sudo and writes
            # no audit row for a plan, and only `--plan` is accepted: there is nothing to run.
            # It runs on the server only, because the container it reads is the server's.
            _server_only(ctx)
            if mode != "plan":
                raise Refused("eavesdropper-status only reads: pass --plan")
            if target != EAVESDROPPER_TARGET:
                raise Refused("only the server's eavesdropper has a status here")
            document = reason = None
            module = _load_reduced_status(ctx)
            if module is None:
                reason = "module_unavailable"
            else:
                document, reason = read_eavesdropper_status(ctx)
            if document is not None:
                try:
                    reduced = module.reduce_status(document, ctx.now(), "server")
                except Exception:  # noqa: BLE001 - an unusable module is the same answer
                    document, reason = None, "module_unavailable"
            if document is None:
                # Not a refusal (the request was fine) and not a failed command: the status
                # cannot be shown.  The reason word is fixed, and no path or docker text is kept.
                answer.update(
                    ok=False,
                    result="unavailable",
                    detail=EAVESDROPPER_UNAVAILABLE[reason],
                    errorCode=reason,
                )
                return answer, 1
            answer.update(
                ok=True,
                result="planned",
                detail="read-only status of the server's eavesdropper",
                status=reduced,
            )
            return answer, 0
        if scope == "server" and action == EAVESDROPPER_SETTINGS_VERB:
            # Allowlisted settings of the Eavesdropper's live config.  `--plan` reads or plans
            # and takes no lock and writes no audit row;  `--yes` is the apply, under the one
            # action lock, with one audit row that names no setting and no value.  The request
            # itself is on standard input, never in the command, and an apply there must name the
            # plan's hash (refused before the lock otherwise).  The `--from-muster` route has no
            # approval form for this verb, so it is refused there outright.
            audit_target = EAVESDROPPER_SETTINGS_AUDIT_TARGET
            if require_approval:
                raise Refused("eavesdropper-settings is not offered on this route")
            _server_only(ctx)
            if target != EAVESDROPPER_SETTINGS_TARGET:
                raise Refused("only the server's Eavesdropper has settings here")
            edit_action, changes, remove, expect, request_id, created_at = (
                eavesdropper_settings_request_from_stdin(ctx, mode)
            )
            with contextlib.ExitStack() as held:
                if mode == "yes" and not lock_held:
                    held.enter_context(action_lock(ctx))
                fields, code = eavesdropper_settings(
                    ctx,
                    edit_action,
                    changes,
                    expect,
                    remove=remove,
                    request_id=request_id,
                    created_at=created_at,
                )
            answer.update(fields)
            if mode == "yes":
                audit_run(ctx, scope, action, target, audit_target, answer, None, extra)
            return answer, code
        if scope == "server" and action == TEST_WAKE_VERB:
            # One dry-run wake to one exact chat of the letter registry.  Both `--plan` and `--yes`
            # confirm the chat in the registry first and refuse a chat that is gone or not one row;
            # `--plan` then shows the one command and runs nothing, and `--yes` confirms the chat
            # again under the one action lock, runs it and writes one audit row naming the chat.
            # The `--from-muster` route has no approval form for it, so it is refused there.
            if require_approval:
                raise Refused("test-wake is not offered on this route")
            _server_only(ctx)
            chat = test_wake_target(target)
            answer["commands"] = [test_wake_argv(chat)]
            if mode == "plan":
                confirm_test_wake_target(ctx, chat)
                answer.update(
                    ok=True,
                    result="planned",
                    detail=f"sends the wake router one dry-run wake addressed to {_test_wake_name(chat)};  "
                    "the router picks as for a real wake, delivers nothing and logs one test receipt",
                    testWakeTarget={
                        key: chat[key] for key in ("seat", "letter", "generation", "host")
                    },
                )
                return answer, 0
            with contextlib.ExitStack() as held:
                if not lock_held:
                    held.enter_context(action_lock(ctx))
                confirm_test_wake_target(ctx, chat)
                if isinstance(reason_out, dict):
                    reason_out["started"] = True
                try:
                    fields, code = run_test_wake(ctx, chat)
                except Exception:  # noqa: BLE001 - a run that may have sent still gets its one audit row
                    fields, code = (
                        {
                            "ok": False,
                            "result": "failed",
                            "detail": TEST_WAKE_ERRORS["test_wake_failed"],
                            "errorCode": "test_wake_failed",
                            "testWake": None,
                        },
                        1,
                    )
            answer.update(fields)
            audit_run(ctx, scope, action, target, target, answer, None, extra)
            return answer, code
        if scope == "server" and action in PAUSE_VERBS:
            # The Eavesdropper's kill switch (AFC-832).  Both `--plan` and `--yes` confirm the target
            # against the Eavesdropper's status first, and a resume with nothing to lift is refused;
            # `--plan` then shows the one command and the pause in force and runs nothing, and `--yes`
            # confirms again under the one action lock, runs it, reads the result back from the
            # status and writes one audit row.  The `--from-muster` route has no approval form for
            # it, so it is refused there.
            if require_approval:
                raise Refused(f"{action} is not offered on this route")
            _server_only(ctx)
            seat, current = pause_checks(ctx, action, target)
            answer["commands"] = [pause_argv(action, seat)]
            if mode == "plan":
                answer.update(
                    ok=True, result="planned", detail=pause_detail(action, seat), pause=current
                )
                return answer, 0
            with contextlib.ExitStack() as held:
                if not lock_held:
                    held.enter_context(action_lock(ctx))
                # The pause file may have changed since the plan (an owner DM, a drain):  every check
                # runs again here, under the one action lock, just before the command.
                seat, _current = pause_checks(ctx, action, target)
                if isinstance(reason_out, dict):
                    reason_out["started"] = True
                try:
                    fields, code = run_pause(ctx, action, seat)
                except Exception:  # noqa: BLE001 - a run that may have changed the pause still gets its one audit row
                    fields, code = (
                        {
                            "ok": False,
                            "result": "unknown",
                            "detail": PAUSE_ERRORS["pause_failed"],
                            "errorCode": "pause_failed",
                            "pause": None,
                        },
                        1,
                    )
            answer.update(fields)
            audit_run(ctx, scope, action, target, target, answer, None, extra)
            return answer, code
        if scope == "server" and action in OPERATOR_READS:
            # A read of the server Operator's session registry or wake records, reduced to
            # letters, names, counts, ids, code words and times.  Like eavesdropper-status it
            # takes no lock, asks for no sudo, writes no audit row for a plan and refuses
            # `--yes` (audited, like every refused `--yes`).
            fields, code = operator_read(ctx, action, target, mode)
            answer.update(fields)
            return answer, code
        if scope == "server" and action == ROUTER_HEALTH_VERB:
            fields, code = router_health_read(ctx, target, mode)
            answer.update(fields)
            return answer, code
        if scope == "server" and action in ("resource-status", "resource-policy"):
            if not config["resourcePolicy"]:
                raise Refused(
                    "coding resource controls are not in the allowlist", reason="allowlist_miss"
                )
            # -I omits the script directory. Only this reviewed sibling directory is
            # added; neither the request nor the environment selects an import path.
            scripts = str(Path(__file__).resolve().parent)
            if scripts not in sys.path:
                sys.path.insert(0, scripts)
            from fleet_resource_control import handle as handle_resource

            # The route's switch goes down to fleet_resource_control, which compares the plan hash
            # itself, under its own lock.
            routed = (
                {
                    "require_approval": True,
                    "approval": approval,
                    "source": MUSTER_VIA,
                    "plan_bytes": plan_bytes,
                }
                if require_approval
                else {}
            )
            if mode == "yes" and action == "resource-policy":
                # A write holds the same one-action lock as every other `--yes` write.
                with contextlib.ExitStack() as held:
                    if not lock_held:
                        held.enter_context(action_lock(ctx))
                    if isinstance(reason_out, dict):
                        reason_out["started"] = True  # the write itself decides: see above
                    resource_answer, resource_code = handle_resource(
                        ctx, action, target, mode, **routed
                    )
                if isinstance(reason_out, dict) and resource_answer.get("errorCode") == (
                    "revision_stale"
                ):
                    reason_out["reason"] = "revision_stale"
                if require_approval:
                    # A `--from-muster` request leaves one row in the helper's own audit as well.
                    audit_run(
                        ctx,
                        scope,
                        action,
                        target,
                        target.split(".", 1)[0],
                        resource_answer,
                        None,
                        extra,
                    )
                return resource_answer, resource_code
            return handle_resource(ctx, action, target, mode, **routed)
        with contextlib.ExitStack() as held:
            # A logs run only reads the journal, so it takes no write lock; a `--from-muster` run
            # takes it for logs too, unless the caller already holds it.
            if (
                mode == "yes"
                and not lock_held
                and (require_approval or not (scope == "server" and action == "logs"))
            ):
                held.enter_context(action_lock(ctx))
            commands, note, audit_target = plan_request(ctx, config, scope, action, target)
            if scope == "server" and action == "logs":
                # The unit whose journal the plan reads, for the caller to show.  Only this answer
                # carries it: the signed `--from-muster` plan does not, and its commands name it.
                answer["logsUnit"] = config["units"][target]["logsUnit"]
            if scope == "server" and action == "redeploy":
                # The name the audit row records (`redeploy_audit_target`, so the placeholder for a
                # missing, blank or uuid name), in the printable ASCII that the signed plan's
                # `auditTarget` uses.  The audit row keeps the real name and the answer carries the
                # printable form.  Muster shows it as the authoritative name, and the `--yes`
                # answer repeats it.
                answer["resourceName"] = printable_ascii(
                    redeploy_audit_target(scope, action, target, audit_target)
                )
            if require_approval and mode == "yes":
                check_approved_plan(
                    approval,
                    plan_bytes,
                    plan_object(scope, action, target, commands, audit_target),
                )
            answer["commands"] = commands
            if mode == "yes" and isinstance(reason_out, dict):
                # From here an execute function may begin the action.  The `--from-muster` backend
                # reads this, so that an exception out of this function after this point is `unknown`
                # and one before it is `failed`; no answer carries it.
                reason_out["started"] = True
            if mode == "plan":
                answer.update(ok=True, result="planned", detail=note)
                code = 0
            elif scope == "server" and action == "logs":
                detail, text, log_lines = execute_logs(ctx, commands)
                answer.update(ok=True, result="done", detail=detail, output=text, lines=log_lines)
                code = 0
            elif scope == "server" and action == "update":
                receipt, code = execute_update(ctx, config, target, commands)
                answer.update(receipt)
            elif scope == "server" and action == "redeploy":
                detail = execute(ctx, scope, action, target, commands)
                answer.update(
                    ok=True,
                    result="submitted",
                    detail=detail,
                    executionState="submitted",
                    verified=False,
                )
                code = 0
            else:
                answer.update(
                    ok=True, result="done", detail=execute(ctx, scope, action, target, commands)
                )
                answer["completedCommands"] = len(commands)
                code = 0
    except Refused as exc:
        answer.update(ok=False, result="refused", detail=str(exc))
        if exc.error_code:
            answer["errorCode"] = exc.error_code
        if isinstance(reason_out, dict):
            # The `--from-muster` backend asks for the planner's reason; the answer never carries it.
            reason_out["reason"] = exc.reason
        code = 2
    except Failed as exc:
        answer.update(ok=False, result="failed", detail=str(exc))
        if exc.error_code:
            answer["errorCode"] = exc.error_code
        if exc.completed is not None:
            answer["completedCommands"] = exc.completed
        if exc.timed_out and (
            require_approval or (scope == "server" and action in ("redeploy", *VM_ACTIONS))
        ):
            # Started and killed at its time limit: the route's word is `unknown`, in the answer and
            # in the one audit row (section 13).  A caller without the route's switch still gets
            # `failed`, as ever,  except for a redeploy:  its POST may have been applied before
            # the server error,  so `failed` would tell the operator that nothing was deployed.
            answer["result"] = "unknown"
        code = 1
    if mode == "yes" and not (scope == "server" and action == "update-status"):
        audit_run(ctx, scope, action, target, audit_target, answer, log_lines, extra)
    return answer, code


def audit_run(ctx, scope, action, target, audit_target, answer, log_lines, extra):
    """The one audit row of a `--yes` request, and the `auditID` and `auditTarget` it adds to `answer`."""
    if scope == "server" and action == "redeploy":
        audit_target = redeploy_audit_target(scope, action, target, audit_target)
    route = None
    if scope == "server" and action == "update":
        direct = [UPDATE_SYSTEMCTL, "start", "--no-block", FLEET_CLI_UPDATE_UNIT]
        if answer["commands"] == [[SUDO, "-n"] + direct]:
            route = "sudo-system-update"
        elif ctx.uid == 0 and answer["commands"] == [direct]:
            route = "root-system-update"
    written_result = answer["result"]
    if extra is not None and written_result == "refused":
        if muster_refusal_code(answer) == "plan_mismatch":
            extra = dict(extra, errorCode="plan_mismatch")
        else:
            # The nonce is spent by now, so any other refusal of the run is a fault of the run, and
            # its one row says `failed` (section 14); an error code belongs to a refusal only.
            written_result = "failed"
    row_id = secrets.token_hex(6)
    written_target = (audit_target or "")[:120]
    if audit(
        ctx,
        scope,
        action,
        written_target,
        written_result,
        lines=log_lines if written_result == "done" else None,
        route=route,
        invocation_id=answer.get("invocationID"),
        verified=answer.get("verified"),
        baseline=answer.get("baselineStartMonotonic"),
        row_id=row_id,
        extra=extra,
    ):
        # Only a row that was written is named, so the caller never links to nothing.
        answer["auditID"] = row_id
        answer["auditTarget"] = written_target


# MARK: - The --from-muster entry


def _compile_module(source, file_name, module_name, required_attr):
    """A fresh module run in memory from `source`, or None when it fails to load.

    No import system, no sys.path, no __pycache__ and no second open of any path, as for the
    reducer."""
    try:
        code = compile(source, file_name, "exec", dont_inherit=True)
        module = types.ModuleType(module_name)
        exec(code, module.__dict__)  # noqa: S102 - the bytes were just judged trusted
    except (Exception, SystemExit):  # noqa: BLE001 - any load failure is the same answer
        return None
    return module if callable(getattr(module, required_attr, None)) else None


def _load_muster_module(ctx, candidates, module_name, required_attr):
    """A sibling module of this file, or None when it cannot be trusted or loaded.

    `candidates` are its places below the helper's folder, tried in order; the first that exists
    and is trusted is the one.  The bytes come from `_read_module_source` (the same open-by-descriptor,
    fstat-judged read as the reducer's, with its installed-layout and checkout owner rules), so
    nothing in the request or the environment selects a file, and a file swapped in after the check
    changes nothing."""
    for parts in candidates:
        source = _read_module_source(ctx, parts, MUSTER_MODULE_MAX_BYTES)
        if source is not None:
            return _compile_module(source, parts[-1], module_name, required_attr)
    return None


def _load_muster_modules(ctx):
    """(muster_approval, muster_trust_files) or None.  Both are needed, or neither is used.

    The shared /etc/muster reader is installed flat beside the helper, and the repository keeps its
    one source file in `muster_agent/` (server-route-spec section 10), so a checkout is read from there."""
    trust_files = _load_muster_module(
        ctx,
        ((MUSTER_TRUST_FILES_NAME,), (MUSTER_AGENT_DIR, MUSTER_TRUST_FILES_NAME)),
        "muster_trust_files",
        "read_trust_files",
    )
    approval = _load_muster_module(
        ctx, ((MUSTER_MODULE_FILE,),), "muster_approval", "handle_request"
    )
    if trust_files is None or approval is None:
        return None
    return approval, trust_files


class _MusterLock:
    """The one action lock, with its refusals turned into the approval module's own."""

    def __init__(self, ctx, module):
        self._ctx = ctx
        self._module = module
        self._held = None

    def __enter__(self):
        self._held = action_lock(self._ctx)
        try:
            self._held.__enter__()
        except Refused as exc:
            if exc.error_code == "action_busy":
                raise self._module.LockBusy from None
            raise self._module.LockUnsafe from None
        return self

    def __exit__(self, *exc_info):
        return self._held.__exit__(*exc_info)


def _sibling(name):
    """A module of the helper's own folder, through the one path the other verbs use."""
    scripts = str(Path(__file__).resolve().parent)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    return importlib.import_module(name)


class _MusterBackend:
    """What `muster_approval` needs from this process: the plan, the read, the run, the audit row and
    the one action lock.  Each is the helper's own shared function, called as it always is, plus the
    route's `require_approval` where a run is concerned."""

    def __init__(self, ctx, module):
        self.ctx = ctx
        self.module = module

    def lock(self):
        return _MusterLock(self.ctx, self.module)

    def target_ok(self, verb, target):
        """True when `target` has the shape this verb's target must have (server-route-spec section 4).

        This is grammar only, so that the module can refuse `bad_command` at P2 before it counts the
        request.  Whether the word names something the allowlist allows is for the planner, which
        refuses `plan_refused` with the reason `allowlist_miss`."""
        if verb in ACTIONS or verb == "logs":
            return UNIT_RE.fullmatch(target) is not None
        if verb == "update":
            return UPDATE_RE.fullmatch(target) is not None
        if verb == "redeploy":
            return UUID_RE.fullmatch(target) is not None
        if verb in VM_ACTIONS:
            return VM_TARGET_RE.fullmatch(target) is not None
        if verb == "update-status":
            match = UPDATE_STATUS_RE.fullmatch(target)
            return match is not None and int(match.group(2)) <= UINT64_MAX
        if verb == "resource-status":
            return target == "coding"
        if verb == "resource-policy":
            try:
                _sibling("fleet_resource_control").parse_target(target)
            except Exception:  # noqa: BLE001 - its own refusal class, and any fault, mean no
                return False
            return True
        if verb == "seat-inventory":
            inventory = _sibling("fleet_seat_inventory")
            return inventory.PLATFORM_RE.fullmatch(target) is not None and (
                target in inventory.PLATFORMS
            )
        return False

    def plan_bytes(self, verb, target):
        """The canonical plan bytes that a run of this verb and target would hash.

        Refuses with BackendRefused when the shared planner refuses: its `code` is the planner's reason
        (its own `error_code` when it gives one, else `allowlist_miss`, `report_stale` or
        `revision_stale`), or None for a fault that is no refusal (the module answers
        `internal_error`)."""
        ctx = self.ctx
        try:
            config = load_config(ctx.config_path)
            if verb == "resource-policy":
                if not config["resourcePolicy"]:
                    raise Refused(
                        "coding resource controls are not in the allowlist", reason="allowlist_miss"
                    )
                handle_resource = _sibling("fleet_resource_control").handle
                answer, code = handle_resource(
                    ctx,
                    verb,
                    target,
                    "plan",
                    require_approval=True,
                    source=MUSTER_VIA,
                    plan_bytes=self.module.canonical_bytes,
                )
                if code != 0 or not isinstance(answer.get("plan"), dict):
                    raise Refused(
                        answer.get("detail") or "the resource plan cannot be built",
                        reason="revision_stale"
                        if answer.get("errorCode") == "revision_stale"
                        else None,
                    )
                plan = answer["plan"]
            else:
                commands, _note, audit_target = plan_request(ctx, config, "server", verb, target)
                plan = plan_object("server", verb, target, commands, audit_target)
            return self.module.canonical_bytes(plan)
        except Refused as exc:
            raise self.module.BackendRefused(str(exc), exc.reason) from None
        except Failed as exc:
            raise self.module.BackendRefused(str(exc)) from None
        except ValueError:
            raise self.module.BackendRefused("the plan cannot be written canonically") from None

    def read(self, verb, target):
        reason = {}
        answer, _code = handle(self.ctx, "server", verb, target, "plan", reason_out=reason)
        if answer.get("result") == "refused":
            raise self.module.BackendRefused(answer.get("detail", ""), reason.get("reason"))
        output = json.dumps(answer, sort_keys=True).encode("utf-8")
        return self.module.ReadResult(answer.get("detail", ""), output)

    def run(self, verb, target, approval):
        reason = {}
        try:
            answer, _code = handle(
                self.ctx,
                "server",
                verb,
                target,
                "yes",
                require_approval=True,
                approval=approval,
                lock_held=True,
                plan_bytes=self.module.canonical_bytes,
                reason_out=reason,
            )
        except Exception:
            # An exception out of the shared function: the module needs to know whether it was
            # raised before the action could have begun (`failed`) or after (`unknown`).
            raise self.module.RunFault(started=bool(reason.get("started"))) from None
        result = answer.get("result")
        detail = answer.get("detail", "")
        if result == "refused":
            if answer.get("errorCode") == "plan_mismatch":
                return self.module.RunResult(
                    "refused", detail, None, answer.get("auditID"), "plan_mismatch"
                )
            # Any other refusal inside the run happens after the nonce is spent, so for the route it
            # is a fault of the run: the module answers a `failed` result that names the reason.
            why = reason.get("reason")
            named = f"plan_refused: {why}" if why in MUSTER_PLAN_REASONS else "internal_error"
            return self.module.RunResult("refused", named, None, answer.get("auditID"))
        # `unknown` (a policy write that was sent and not confirmed) stays `unknown`: section 13's
        # word for work that was started and whose end could not be observed.  Anything else that is
        # not done or submitted is a failure.
        outcome = {"done": "done", "submitted": "submitted", "unknown": "unknown"}.get(
            result, "failed"
        )
        return self.module.RunResult(outcome, detail, answer.get("output"), answer.get("auditID"))

    def audit(self, scope, verb, target, result, fields):
        """One row for the module: its target goes through the same mapping as the helper's own rows,
        so a Coolify uuid is never written."""
        written = redeploy_audit_target(scope, verb, target, None)
        return audit(self.ctx, scope, verb, written, result, extra=fields)


def _muster_config(module, hooks):
    """The configuration of this run: production's, unless a test hands one in."""
    settings = hooks.get("config")
    if settings is None:
        return module.production_config()
    if settings.get("clock") is not None:
        clock = settings["clock"]
    elif "now" in settings:
        fixed = settings["now"]

        def clock():
            return fixed
    else:
        clock = time.time
    return module.MusterConfig(
        etc_dir=settings["etc_dir"],
        state_dir=settings["state_dir"],
        root_uid=settings["root_uid"],
        uid=settings["uid"],
        clock=clock,
        clock_state=settings.get("clock_state"),
    )


def _empty_environment(home):
    """Empty this process's environment, leaving a fixed HOME and PATH.

    What this covers: what the code loaded after this point reads from the environment (the proxy
    variables of `urllib.request`, which the helper imports inside the function that uses it, the
    settings of `ssl` and of `cryptography`, which the modules this entry loads afterwards import, and
    the locale), and the environment the children get (a fixed HOME and PATH; `os.environ.clear` also
    clears the C environment).  What it does not cover, because it comes first: the interpreter's own
    start and the standard modules imported at the top of the file.  `hashlib` is one, and OpenSSL
    reads its configuration (`OPENSSL_CONF`) when `hashlib` is imported, so that variable is honoured
    before this runs.  `python3 -I` ignores the `PYTHON*` variables and sshd passes only the names its
    `AcceptEnv` allows, but a clean start is the forced command's: it starts the interpreter with an
    empty environment and passes `SSH_ORIGINAL_COMMAND` through by name (`env -i` alone would drop the
    one variable that is read first)."""
    os.environ.clear()
    os.environ["HOME"] = home
    os.environ["PATH"] = MUSTER_CHILD_ENV["PATH"]


def run_from_muster(argv, ctx=None, out=None, muster=None):
    """The `--from-muster` entry: one request in, one signed answer out.  Returns the exit status.

    The forced command passes nothing but `argv`: `ctx`, `out` and `muster` are for the tests.
    `muster` is a dict with optional `config` (settings for `MusterConfig`), `ssh_command` and `stdin`
    (bytes); without it everything is production's: constants, the account database, the real
    clock, `SSH_ORIGINAL_COMMAND` and standard input.  The one environment variable this branch reads
    is `SSH_ORIGINAL_COMMAND`, read first; the environment is then emptied (see
    `_empty_environment`) before the approval module and `cryptography` are loaded, and the child
    environment is fixed.

    `muster trust-list chain --yes` is the one request that stores the trust list (the module's docstring
    says how): until a chain has been accepted the route is inert, and every approval is
    `no_trust_list`."""
    out = out or sys.stdout
    hooks = muster or {}
    try:
        ssh_command = (
            hooks["ssh_command"]
            if "ssh_command" in hooks
            else os.environ.get("SSH_ORIGINAL_COMMAND")
        )
        import pwd

        home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
        _empty_environment(str(home))
        if ctx is None:
            ctx = Context(home=home, environ={"HOME": str(home), **MUSTER_CHILD_ENV})
        modules = _load_muster_modules(ctx)
        if modules is None:
            out.write(
                json.dumps(MUSTER_UNSIGNED_ANSWER, sort_keys=True, separators=(",", ":")) + "\n"
            )
            return 2
        module, trust_files = modules
        config = _muster_config(module, hooks)
        if "stdin" in hooks:
            data = hooks["stdin"]

            def read_stdin(limit):
                return data[: limit + 1]
        else:

            def read_stdin(limit):
                return module.read_stdin_limited(0, limit)

        answer, code = module.handle_request(
            config,
            _MusterBackend(ctx, module),
            ssh_command,
            argv == [MUSTER_ENTRY],
            read_stdin,
            trust_files,
        )
        out.write(module.encode_answer(answer))
        return code
    except Exception:  # noqa: BLE001 - nothing may escape as a traceback
        out.write(json.dumps(MUSTER_UNSIGNED_ANSWER, sort_keys=True, separators=(",", ":")) + "\n")
        return 2


# MARK: - Command line


class _QuietParser(argparse.ArgumentParser):
    """Refuses instead of printing argparse's own usage text and exiting."""

    def error(self, message):
        raise Refused("usage: (mac|pm2|server) ACTION TARGET (--plan|--yes) [--json]")


def parse_request(argv):
    """(scope, action, target, mode, json) from a verb argv, or Refused.  Exactly one target."""
    parser = _QuietParser(prog=TOOL, add_help=False)
    parser.add_argument("scope", choices=("mac", "pm2", "server"))
    parser.add_argument("action")
    parser.add_argument("target")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--plan", action="store_true")
    group.add_argument("--yes", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    mode = "plan" if args.plan else "yes" if args.yes else None
    return args.scope, args.action, args.target, mode, args.json


def parse_ssh_command(text):
    """The verb argv inside SSH_ORIGINAL_COMMAND, or Refused.

    Server verbs only, one target, one of --plan or --yes, an optional --json, nothing else."""
    if not isinstance(text, str) or not SSH_SAFE_RE.fullmatch(text):
        raise Refused("the ssh command is missing or has characters that are not allowed")
    try:
        words = shlex.split(text)
    except ValueError:
        raise Refused("the ssh command cannot be split") from None
    flags = [w for w in words if w.startswith("-")]
    plain = [w for w in words if not w.startswith("-")]
    if len(plain) != 3 or plain[0] != "server":
        raise Refused("only a server verb with one target is accepted over ssh")
    if (
        plain[1]
        not in ACTIONS
        + VM_ACTIONS
        + (
            "update",
            "update-status",
            "unit-status",
            "redeploy",
            "logs",
            "resource-status",
            "resource-policy",
            "seat-inventory",
            "eavesdropper-status",
            EAVESDROPPER_SETTINGS_VERB,
            "operator-sessions",
            "operator-wakes",
            ROUTER_HEALTH_VERB,
            TEST_WAKE_VERB,
        )
        + PAUSE_VERBS
    ):
        raise Refused("unknown server verb")
    if words[:3] != plain:
        raise Refused("the verb and target come first")
    if len(set(flags)) != len(flags) or any(f not in ("--plan", "--yes", "--json") for f in flags):
        raise Refused("only --plan, --yes and --json are accepted over ssh")
    if ("--plan" in flags) == ("--yes" in flags):
        raise Refused("pass exactly one of --plan or --yes")
    return words


def run_eavesdropper_settings(argv, ctx, out):
    """`eavesdropper-settings get|plan|apply ...` from a command line (never from ssh):  the exit status.

    `--set KEY=VALUE` (repeatable) names a change, its value read as TOML.  `--remove
    KEY.SUBKEY` (repeatable) names a sub-key a whole-table value is meant to drop.  `--file PATH` is the
    file to act on, edited by the module in this process;  without it the server's container is
    used, on the server only.  `apply` needs `--yes`, holds the one action lock and writes one
    audit row.  `--expect` is a plan's `planSHA256`.  It is optional with `--file`, which edits
    a copy or a fixture.  Without `--file` the apply edits the live file, so `--expect` is
    required (`plan_hash_required`) and must be 64 lowercase hex characters (`plan_hash_invalid`),
    both checked before the action lock."""
    as_json = "--json" in argv
    answer = {
        "ok": False,
        "verb": EAVESDROPPER_SETTINGS_VERB,
        "target": EAVESDROPPER_SETTINGS_AUDIT_TARGET,
        "commands": [],
        "result": "refused",
        "detail": "",
    }
    action = None
    code = 2
    try:
        parser = _QuietParser(prog=TOOL, add_help=False)
        # Canonical writes use only the owner-authenticated server route, which
        # requires --yes and owns the action lock and audit row.
        parser.add_argument("action", choices=("get", "plan", "apply"))
        parser.add_argument("--set", action="append", default=[], dest="changes")
        parser.add_argument("--remove", action="append", default=[])
        parser.add_argument("--file")
        parser.add_argument("--expect")
        parser.add_argument("--yes", action="store_true")
        parser.add_argument("--json", action="store_true")
        try:
            args = parser.parse_args(argv)
        except Refused:
            raise Refused(
                "usage: eavesdropper-settings get|plan|apply [--set KEY=VALUE ...] "
                "[--remove KEY.SUBKEY ...] [--file PATH] [--expect SHA256] [--yes] [--json]"
            ) from None
        action = args.action
        answer["verb"] = "%s %s" % (EAVESDROPPER_SETTINGS_VERB, action)
        if action == "get" and (args.changes or args.remove or args.expect or args.yes):
            raise Refused("get takes no --set, --remove, --expect or --yes")
        if action == "plan" and (args.expect or args.yes):
            raise Refused("plan takes no --expect or --yes")
        if action == "apply" and not args.yes:
            raise Refused("pass --yes to apply, or use plan to see the changes")
        if args.file is not None and not args.file.strip():
            # The editor reads an empty path as the live file, so an empty --file must never
            # count as "a file was named" and slip past the live-file rules below.
            raise Refused("--file needs a path", error_code="usage")
        if args.file is None and not ctx.platform.startswith("linux"):
            raise Refused("pass --file PATH:  the live file is in the server's container")
        if action == "apply" and args.file is None:
            # Without `--file` the apply edits the live file in the container, so it must name
            # the plan's hash, as the server `--yes` form must.  Refused before the action lock.
            if args.expect is None:
                raise Refused(
                    "an apply to the live file must carry the plan's hash as --expect;  "
                    "run plan first and pass the planSHA256 it prints",
                    error_code="plan_hash_required",
                )
            if not EAVESDROPPER_SETTINGS_PLAN_SHA256_RE.fullmatch(args.expect):
                raise Refused(
                    "--expect must be the plan's planSHA256, 64 lowercase hex characters",
                    error_code="plan_hash_invalid",
                )
        changes = None
        if action != "get":
            module = _load_eavesdropper_settings_editor(ctx)
            changes = {}
            for text in args.changes:
                try:
                    key, value = module.parse_assignment(text)
                except module.Refusal as exc:
                    raise Refused(exc.detail, error_code=exc.code) from None
                if key in changes:
                    raise Refused("a setting is named twice", error_code="usage")
                changes[key] = value
        with contextlib.ExitStack() as held:
            if action == "apply":
                held.enter_context(action_lock(ctx))
            fields, code = eavesdropper_settings(
                ctx, action, changes, args.expect, file=args.file, remove=args.remove
            )
        answer.update(fields)
    except Refused as exc:
        answer.update(ok=False, result="refused", detail=str(exc))
        if exc.error_code:
            answer["errorCode"] = exc.error_code
        code = 2
    except Failed as exc:
        answer.update(ok=False, result="failed", detail=str(exc))
        if exc.error_code:
            answer["errorCode"] = exc.error_code
        code = 1
    if action == "apply":
        audit_run(
            ctx,
            EAVESDROPPER_SETTINGS_VERB,
            action,
            "",
            EAVESDROPPER_SETTINGS_AUDIT_TARGET,
            answer,
            None,
            None,
        )
    emit(answer, as_json, out)
    return code


def sanitize_for_terminal(text):
    """Journal text with escape and control sequences removed, for a terminal.

    Newlines and tabs stay.  The JSON answer keeps the text as the journal held it."""
    kept = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\x1b":
            index += 1
            if index < len(text) and text[index] == "[":
                index += 1
                while index < len(text) and not "@" <= text[index] <= "~":
                    index += 1
                index += 1
            elif index < len(text) and text[index] == "]":
                index += 1
                while index < len(text) and text[index] not in ("\x07", "\x1b"):
                    index += 1
                if index < len(text) and text[index] == "\x07":
                    index += 1
            elif index < len(text):
                index += 1
            continue
        if char in ("\n", "\t") or not (ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F):
            kept.append(char)
        index += 1
    return "".join(kept)


def emit(answer, as_json, out):
    if as_json:
        out.write(json.dumps(answer, sort_keys=True) + "\n")
        return
    out.write(f"{answer['result']}: {answer['verb']} {answer['target']}")
    out.write(f" ({answer['detail']})\n" if answer["detail"] else "\n")
    for argv in answer["commands"]:
        out.write("  " + " ".join(shlex.quote(a) for a in argv) + "\n")
    if answer.get("output"):
        out.write(sanitize_for_terminal(answer["output"]))


def main(argv=None, ctx=None, out=None, muster=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if SETTINGS_RECEIVE in argv:
        out = out or sys.stdout
        environment = os.environ if ctx is None else ctx.environ
        if argv != [SETTINGS_RECEIVE] or "SSH_ORIGINAL_COMMAND" in environment:
            out.write(
                json.dumps(
                    {
                        "ok": False,
                        "result": "refused",
                        "errorCode": "bootstrap_unavailable",
                        "unavailableSource": "operator_settings_bootstrap",
                    }
                )
                + "\n"
            )
            return 2
        if ctx is None:
            import pwd

            ctx = Context(home=Path(pwd.getpwuid(os.getuid()).pw_dir), environ={})

        def expired(signum, frame):
            raise TimeoutError()

        prior = signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, 30)
        try:
            answer, code = receive_settings_bootstrap(ctx)
        except Exception:  # noqa: BLE001 - the local receiver never emits input or provider text
            answer, code = (
                {
                    "ok": False,
                    "result": "refused",
                    "errorCode": "bootstrap_unavailable",
                    "unavailableSource": "operator_settings_bootstrap",
                },
                2,
            )
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, prior)
        out.write(json.dumps(answer, sort_keys=True) + "\n")
        return code
    if MUSTER_ENTRY in argv:
        # Before anything reads the environment into a Context: this branch builds its own.
        return run_from_muster(argv, ctx, out, muster)
    ctx = ctx or Context()
    out = out or sys.stdout
    if argv and argv[0] == EAVESDROPPER_SETTINGS_VERB:
        # A command-line verb of its own shape.  The ssh gate below never comes here:  its words
        # replace `argv` after this line and must begin with `server`.
        return run_eavesdropper_settings(argv[1:], ctx, out)
    if "--from-ssh" in argv:
        # The forced command: nothing but --from-ssh may come from the command line, and
        # the answer is always JSON.
        if argv != ["--from-ssh"]:
            emit(_refusal("--from-ssh takes no other arguments"), True, out)
            return 2
        try:
            words = parse_ssh_command(ctx.environ.get("SSH_ORIGINAL_COMMAND"))
        except Refused as exc:
            emit(_refusal(str(exc)), True, out)
            return 2
        argv = words
        force_json = True
    elif argv == ["--check-token"]:
        # Local only: the ssh gate above accepts nothing but a server verb.
        answer, code = check_token(ctx)
        emit(answer, True, out)
        return code
    else:
        force_json = False
    try:
        scope, action, target, mode, as_json = parse_request(argv)
    except Refused as exc:
        emit(_refusal(str(exc)), force_json or "--json" in argv, out)
        return 2
    if force_json and scope != "server":
        emit(_refusal("only a server verb is accepted over ssh"), True, out)
        return 2
    answer, code = handle(ctx, scope, action, target, mode)
    emit(answer, as_json or force_json, out)
    return code


def _refusal(detail):
    return {
        "ok": False,
        "verb": "",
        "target": "",
        "commands": [],
        "result": "refused",
        "detail": detail,
    }


if __name__ == "__main__":
    sys.exit(main())
