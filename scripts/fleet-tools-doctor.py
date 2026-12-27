#!/usr/bin/env python3
"""fleet-tools-doctor:  is this host's fleet tooling current and complete?

One OK / WARN / FAIL line per check, for the Mac and the Hetzner server alike
(docs/protocols/fleet-tool-parity.md says what each check guards).  Names,
commits, versions and booleans only:  never a credential value.

  python3 scripts/fleet-tools-doctor.py [--seats CLAUDE,CODEX [--probe-families]] [--json] [--no-network]
                                        [--probe-enrolled] [--remote ALIAS] [--vms] [--write PATH|-] [--post]

Every row also carries a `state` (AFC-461), the answer Muster shows:
  current   observed equal to the expected revision or version in this run
  stale     installed, but behind (or different from) what is expected
  missing   a required command, file, wrapper or timer is absent
  unknown   the doctor could not tell (no network, a failed probe, an unreachable host)
  absent    an optional tool that is not installed (informational)
A fleet tool is `current` only when it was compared with the tip of refs/heads/main read
from GitHub in this run (`git ls-remote`):  a local origin/main ref is never enough, and
`--no-network` turns every such row `unknown`.

The tool registry (TOOL_REGISTRY below) lists the platform CLIs and dev tools per host,
with whether each is required or optional there and where its latest version is read
(npm, brew on the Mac, or GitHub releases).  Add a row there to cover a new tool.

`--remote ALIAS` reads the server's doctor JSON over a read-only SSH key whose forced command
runs this doctor with `--json`;  `--write PATH` writes the combined Mac + server report that
Muster reads (`-` prints it).  docs/protocols/fleet-tool-parity.md has both owner steps.
On the server, `--json` also carries `serverStatus`:  the collector's
~/.local/state/fleet-tools/server-status.json, when it is a JSON object from
fleet-server-status of at most 512 KiB.  On the Mac, `--remote` with `--write PATH` writes a
valid `serverStatus` to ~/.local/state/fleet-tools/server-status.json (0600, atomically) and
leaves it out of the combined report.

AFC-576:  on the server, `--json` also carries `appProcesses`, the fleet-app process scan of
scripts/fleet_app_processes.py (no argv, no environment).  On the Mac, `--write PATH` also
scans the Mac and writes it, with the server's scan, to app-processes.json beside PATH;  the
server's scan never enters the combined report.  A scan that fails never fails the doctor.

`--vms` pulls each VM named in ~/.config/fleet-tools/vm-hosts.json over its read-only
forced-command key (the key prints `fleet-vm-status.py --json`) into
~/.local/state/fleet-tools/vms/<label>.json, 0600 and atomically.  A missing config is a
no-op.  An answer that is oversize, not JSON, or not a fleet-vm-status report at the schema
version this doctor reads is refused and the previous file stays.  A failed VM never fails
the run.  docs/protocols/fleet-vm-status.md has the config shape and the owner steps.

Checks:
  runtime     the installed fleet-cli release (simple-chat, simple-notes, simple-board, recall, lane,
              fleet-mode) was built from AI-Fleet-Coordinator origin/main
  checkout    each canonical Code checkout that ships a CLI is on
              origin/main:  AI-Fleet-Coordinator, FleetLink
  commands    the fleet tools (simple-chat, simple-notes, simple-board, recall, lane, fleet-mode)
              and fleetlink are on PATH (the Mac also keeps lane and fleet-mode
              in ~/apps, which counts)
  catalogs    the shared contracts ship with the runtime:  tools.json and,
              once AFC-329 lands, the board Linear catalog
  tool-file   the files the recall, lane and fleet-mode tools run from ship with the runtime
  fleet-mode-doc  the Mac's ~/apps/FLEET-MODE.md equals the repo's docs/FLEET-MODE.md (WARN if not)
  seat:<S>    per seat:  Zulip bot, Linear app and FleetLink token key NAMES in Infisical
              (Fleet-OPS /zulip and /linear, AI Fleet Coordinator /fleetlink;  AFC-359:  no credential file is read)
  mcp:codex   Codex registers the fleet's stdio server (simple-chat) and FleetLink when a
              token exists
  mcp:claude  Claude Code registers the same two (the stdio server, FleetLink)
  probe:<S>:<family>  with --probe-families for manually named seats or --probe-enrolled for seats
              enrolled in Infisical:  one harmless read call per family through the seat's own route.
              Scheduled probes require an assigned hosted adapter.  Each row
              is ok (the call answered), policy (a deliberate exclusion for that seat:  information,
              not a failure), config (a credential or installation gap on the route:  red) or
              dispatch (the route is broken, or there is none:  red)
  probe:<S>:tools     whether the seat's route answered tools/list with zero tools
              (an events-only seat lists none, and a cached list then fails every call)
  tool:<T>    each fleet tool's currency (simple-chat, simple-notes, simple-board, recall, lane, fleet-mode,
              fleetlink), then each registry tool's install and version
  updater:<U> the job that keeps the runtime on main (the Mac's runtime-sync LaunchAgent,
              the server's fleet-cli-git-update and fleet-tools-doctor timers);  on the server,
              updater:fleet-server-status.timer also says whether the collector's report is
              fresh and linger is on for the user it runs as
  app-updater:<A>  on the Mac, each app deployment a LaunchAgent keeps on its main (APP_DEPLOYMENTS):
              the job is loaded, not paused, exits cleanly, and the deployment is not stuck behind
              main (AFC-968)
  agent-config  skills, rules blocks, guard hooks and MCP config versus this checkout
              (check only; owner instruction files stay report-only and do not fail the row)

Exit 1 on any FAIL on this host, 0 otherwise.  Standard library only, and Python 3.9 compatible
(the Mac's LaunchAgent runs /usr/bin/python3).
"""

from __future__ import annotations

import argparse
import calendar
import concurrent.futures
import contextlib
import errno
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from pathlib import Path

HOME = Path(os.environ.get("HOME", str(Path.home())))
RUNTIME = HOME / ".local/share/fleet-cli"
# The server paths that carry the integration trees today.  The owner removed the
# /root aliases on 2026-10-25, so a host resolves its trees from the environment
# and keeps these only as the last resort.  The volume a host keeps its trees on
# is named by FLEET_SERVER_VOLUME, never written here.
SERVER_CODE_ROOTS = (Path("/root/Code"), Path("/home/jay/Code"))
REPOS = ("AI-Fleet-Coordinator", "FleetLink")
# The tools both hosts carry (docs/protocols/fleet-tool-parity.md), then FleetLink's CLI.
FLEET_TOOLS = (
    "simple-chat",
    "simple-notes",
    "simple-board",
    "recall",
    "lane",
    "fleet-mode",
    "platform-letter",
)
COMMANDS = (*FLEET_TOOLS, "fleetlink")
# The Mac keeps lane and fleet-mode in ~/apps rather than on PATH.
COMMAND_FALLBACK_DIRS = (HOME / "apps",)
# Where a Mac finds the published runtime (the server reads RUNTIME/current).
MAC_RUNTIME = HOME / "apps/lanes/_managed/fleet/simple-tools-runtime"
# The simple-tools commands the Mac links into the managed runtime:  command name -> entry script.
MAC_SIMPLE_TOOLS = (
    ("simple-chat", "simple-chat"),
    ("simple-notes", "simple-notes"),
    ("simple-board", "simple-board"),
    # AFC-564: the session-letter hook and registry side.  The Mac gets the link only from install.sh, which the
    # runtime sync never runs, so without this row a Mac that lacks it would be silent, and every server hook that
    # reaches the registry through it would fail.
    ("platform-letter", "platform-letter"),
)
# The host's own hook wrappers (AFC-564):  ~/.local/libexec/simple-tools-hooks/<command> is a script that sets the
# registry settings every hook needs and then runs the runtime's script.  install.sh leaves it alone on purpose, so
# the Mac's ~/.local/bin/platform-letter points here and not into the runtime:  the doctor has to know this path.
MAC_HOOKS_DIR = HOME / ".local/libexec/simple-tools-hooks"
# The path fragments that say which runtime a wrapper runs, whichever HOME it was installed under.
RELEASE_PATH_FRAGMENT = ".local/share/fleet-cli/current"
MANAGED_PATH_FRAGMENT = "lanes/_managed/fleet/simple-tools-runtime"
MAC_FLEET_MODE_DOC = HOME / "apps/FLEET-MODE.md"
AFC_REMOTE_URL = "https://github.com/Simple-With-Us/AI-Fleet-Coordinator"
# Coarse git pathspecs that bound the diff;  is_shipped() then applies the exact rules.
SHIPPED = (
    "scripts/simple-chat",
    "scripts/simple-notes",
    "scripts/simple-board",
    "scripts/simple-peer-actions",
    # The git tools CLI entry wrapper and implementation (mirrors the release policy).
    "scripts/simple-git",
    "scripts/git-tools/",
    "scripts/simple_tools/",
    # The AG wake bridge is a root of its own (AFC-665), not under a directory the list already covers;
    # the ZC bridge retired on Nov 21, 2026 (its files deleted after the delivered-and-executed wake proof).
    "scripts/ag-wake-bridge",
    "scripts/linear-board/",
    "fleet-apps.json",
    "scripts/service_zulip.py",
    "docs/protocols/simple-tools-partition.toml",
    "scripts/fleet-cli-release.py",
    "scripts/fleet-ops-eavesdropper-settings.json",
    "scripts/fleet_infisical_bootstrap.py",
    "scripts/fleet_infisical_cli.py",
    "scripts/infisical-scoped.py",
    "scripts/recall",
    "scripts/fleet_rag/",
    "scripts/fleet_lanes/",
    "scripts/fleet_knobs/",
    "scripts/fleet_infisical.py",
    "scripts/fleet-mode",
    "docs/FLEET-MODE.md",
    "docs/protocols/simple-tools-guide.md",
)
# What a fleet-cli release ships:  mirrors shipped_path in scripts/fleet-cli-release.py, so a
# commit that changes only tests or docs under those folders needs no push and is not drift.
# The fallback copy of what a release ships, for a host with no checkout.  With a checkout,
# is_shipped asks the receiver's shipped_path (or allowed_path on an older receiver), so the
# copies cannot drift;  a test pins this copy to the release's EXACT minus REPO_ONLY.
SHIPPED_EXACT = frozenset(
    {
        "scripts/fleet-ops-eavesdropper-settings.json",
        "scripts/simple_tools/server/eavesdropper_settings_edit.py",
        "scripts/simple_tools/server/operator_settings.py",
        "scripts/simple_tools/operator_github_state.py",
        "scripts/simple-chat",
        "scripts/simple-notes",
        "scripts/simple-board",
        # The git tools CLI entry wrapper and implementation (mirrors the release EXACT entries).
        "scripts/simple-git",
        "scripts/git-tools/git",
        "scripts/linear-board/board",
        "scripts/linear-board/board-ids.txt",
        "fleet-apps.json",
        "docs/protocols/simple-tools-partition.toml",
        "scripts/fleet-cli-release.py",
        "scripts/fleet_infisical_bootstrap.py",
        "scripts/service_zulip.py",
        "scripts/fleet_infisical_cli.py",
        "scripts/infisical-scoped.py",
        "scripts/simple_tools/mcp/tools.json",
        "scripts/simple_tools/post_header.py",
        "scripts/simple_tools/mcp/eavesdropper-tools.json",
        "scripts/simple_tools/mcp/renamed-tools.json",
        "scripts/simple_tools/mcp/gb-identities.json",
        "scripts/simple_tools/mcp/notes-tools.json",
        "scripts/simple_tools/mcp/recall-tools.json",
        "scripts/linear-board/catalog/core-tools.json",
        "scripts/simple_tools/mcp/fleetlink-tools.json",
        # AFC-1084:  mirrors the release EXACT entry for the letter_request contract.
        "scripts/simple_tools/mcp/letter-tools.json",
        "scripts/simple-peer-actions",
        "scripts/simple_tools/mcp/peer-actions-tools.json",
        # AFC-1119:  mirrors the release EXACT entry for the secret_consumers_log contract.
        "scripts/simple_tools/mcp/secret-consumers-tools.json",
        # AFC-412 PR2:  mirrors the release EXACT entry for the operator registry outbox exporter.
        "scripts/simple_tools/operator_sheets_export.mjs",
        "scripts/simple_tools/operator_sheets_google.mjs",
        "scripts/simple_tools/operator_sheets_drain.mjs",
        # AFC-412 PR2:  mirrors the release EXACT entry for the Operator chat-thread registry drain.
        "scripts/simple_tools/thread_registry_export.mjs",
        "scripts/simple_tools/registry_export_reader.mjs",
        # AFC-564:  mirrors the release EXACT entry for the OpenCode letter plugin.
        "scripts/simple_tools/opencode_letter_plugin/index.js",
        "scripts/simple_tools/opencode_letter_plugin/wake.js",
        # AFC-665:  mirror the release EXACT entry for the AG wake bridge (the receiver the seat's http
        # routine POSTs to).  The ZC bridge retired on Nov 21, 2026 and its entry went with it.
        "scripts/ag-wake-bridge",
        # The shared scoped client every consumer imports.
        "scripts/fleet_infisical.py",
        "docs/protocols/simple-tools-guide.md",
        "scripts/simple_tools/wake/wake-schema.json",
        "scripts/linear-board/catalog/named-commands.json",
        "scripts/linear-board/catalog/official-mcp-tools.json",
        "scripts/linear-board/catalog/public-inputs.json",
        "scripts/recall",
        "scripts/fleet_rag/__init__.py",
        "scripts/fleet_rag/contribute_guard.py",
        "scripts/fleet_rag/core.py",
        "scripts/fleet_rag/credential_gate.py",
        "scripts/fleet_rag/doctor.py",
        "scripts/fleet_rag/fleet_bearer.py",
        "scripts/fleet_rag/health.py",
        "scripts/fleet_rag/infisical_settings.py",
        "scripts/fleet_rag/public_fallback.py",
        "scripts/fleet_rag/recall_api.py",
        "scripts/fleet_rag/recall_presentation.py",
        "scripts/fleet_rag/scrub.py",
        "scripts/fleet_rag/search_cache.py",
        "scripts/fleet_rag/search_log.py",
        "scripts/fleet_rag/storage_guard.py",
        "scripts/fleet_rag/telemetry.py",
        "scripts/fleet_lanes/bin/lane",
        "scripts/fleet_lanes/__init__.py",
        "scripts/fleet_lanes/doctor.py",
        "scripts/fleet_lanes/guard.py",
        "scripts/fleet_lanes/lane.py",
        "scripts/fleet_lanes/layout.py",
        "scripts/fleet_lanes/placement.py",
        "scripts/fleet_lanes/placement-exceptions.json",
        # AFC-618:  guard.py imports temp_build, so it ships beside it (mirrors the release EXACT entry).
        "scripts/fleet_lanes/temp_build.py",
        "scripts/fleet_knobs/__init__.py",
        "scripts/fleet_knobs/knobs.py",
        "scripts/fleet_knobs/lkg.py",
        "scripts/fleet_knobs/registry.py",
        "scripts/fleet_knobs/source.py",
        "scripts/fleet_knobs/values.py",
        "scripts/fleet-mode",
        "docs/FLEET-MODE.md",
    }
)
STATE = HOME / ".local/state/fleet-tools-doctor.json"
CATALOGS = (
    ("scripts/simple_tools/mcp/tools.json", True),
    ("scripts/linear-board/catalog/named-commands.json", False),
    ("scripts/linear-board/catalog/official-mcp-tools.json", False),
)
_RELEASE_POLICY: list = []

# --- AFC-461:  states, the report Muster reads, and the server route -------------------------
SCHEMA_VERSION = 1  # the doctor's --json document
REPORT_SCHEMA_VERSION = 1  # the combined report file (--write)
REPORT_RELATIVE = ".local/state/fleet-tools/report.json"  # under HOME;  the LaunchAgent's --write
NO_ROUTE = "no read-only route to the server"
SSH_OPTIONS = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=yes")
REMOTE_TIMEOUT = 150  # the server's doctor reads GitHub and npm, so allow it time
# The bound fleet_config puts on a doctor's answer, plus room for the server status it carries.
MAX_REMOTE_BYTES = 2 * 1024 * 1024
SERVER_STATUS_RELATIVE = ".local/state/fleet-tools/server-status.json"  # under HOME, both hosts
SERVER_STATUS_TOOL = "fleet-server-status"
MAX_SERVER_STATUS_BYTES = 512 * 1024
SERVER_LANES_RELATIVE = ".local/state/fleet-tools/server-lanes.json"  # under HOME, both hosts
SERVER_LANES_TOOL = "fleet-server-lanes"
MAX_SERVER_LANES_BYTES = 512 * 1024
# The optional VM pull (AFC-597):  each configured VM answers a forced-command key with
# `fleet-vm-status.py --json`, and the report lands beside the server's, one file per label.
VM_HOSTS_RELATIVE = ".config/fleet-tools/vm-hosts.json"  # under HOME
VMS_RELATIVE = ".local/state/fleet-tools/vms"  # under HOME;  one <label>.json per VM
VM_STATUS_TOOL = "fleet-vm-status"
VM_STATUS_SCHEMA_VERSION = 1
MAX_VM_STATUS_BYTES = 512 * 1024
VM_TIMEOUT = 60  # the collector walks /proc and the checkouts, and prints one document
VM_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
VM_USER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# The destination is an alias or host only:  no "@", so it cannot smuggle a login
# name past the separate user check and make the ssh target ambiguous.
VM_HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
VM_PULL_WORKERS = 8  # hung VMs wait in parallel:  the pull costs one timeout, not N
PROBE_TIMEOUT = 5  # each `<tool> --version`
LATEST_TIMEOUT = 20  # each npm view / brew info
GITHUB_TIMEOUT = 8
# Probes run four at a time:  a burst of a dozen Node and Bun CLIs on a loaded Mac starved each
# other past the 5 second cap under launchd (AFC-461).  A probe or lookup that timed out gets one
# more try afterwards, on its own.
REGISTRY_WORKERS = 4
GRACE_MINUTES = 70  # an hourly timer that fired within this window is still on schedule
# The Mac's runtime sync job (scripts/launchd/com.jay.simple-tools-runtime-sync.plist), every 120 s.
MAC_UPDATER_LABEL = "com.jay.simple-tools-runtime-sync"
# The sync script's own log (~/apps/simple-tools-runtime-sync.sh, $LOG).  launchd's own stdout and
# stderr files stay empty on no-op runs.
MAC_UPDATER_LOG = "~/apps/logs/simple-tools-runtime-sync.log"
# Its state folder (STATE_DIR in scripts/simple-tools-runtime-sync.sh):  the pause file and the
# commit it refused are kept here.
MAC_UPDATER_STATE = ".simple-tools"
# The Mac's app deployments and the LaunchAgent that keeps each on its origin/main (AFC-968).  The
# runtime row above covers only the fleet's own tools, so before this table a paused or skipping app
# updater read as all clear:  Clutch's updater stands down silently on its pause file, and the Code
# keeper logs a skip on every pass and nothing else.  Paths are relative to the home folder.
#   checkout          the deployment the app's jobs run from;  `repo` instead finds it under the
#                     Code roots, as the keeper does
#   pause / badSha    the updater's own pause file and the commit it rolled back, when it has them
#   untrackedBlocks   the updater counts an untracked file as dirty and skips the checkout
#   modeOnlyClears    the updater resets a file-mode-only change itself, so it is no blocker
APP_DEPLOYMENTS = (
    {
        "app": "Clutch",
        "label": "com.jay.clutch-auto-update",
        "checkout": "apps/clutch-runtime",
        "pause": ".clutch/auto-update.pause",
        "badSha": ".clutch/auto-update.bad-sha",
        "log": "~/apps/logs/clutch-auto-update.log",
        "untrackedBlocks": False,
        "modeOnlyClears": True,
    },
    {
        "app": "HogHunter",
        "label": "com.jay.code-main-keeper",
        "repo": "HogHunter",
        "log": "~/apps/logs/code-main-keeper.log",
        "untrackedBlocks": True,
    },
)
# An owner's pause is amber for a day, then red:  a pause nobody lifted is how Clutch sat for weeks.
APP_PAUSE_GRACE_HOURS = 24
# Behind the same main with no blocker found:  amber for this long, then red.  The doctor runs every
# 15 minutes and the updaters every 2 to 5, so an hour is several missed chances to move.
APP_STALL_MINUTES = 60
SERVER_TIMERS = ("fleet-cli-git-update.timer", "fleet-tools-doctor.timer")
# The collector is a systemd user unit for the forced-command user (scripts/systemd), so it
# runs only while that user's manager does:  with linger on, or while someone is logged in.
SERVER_STATUS_TIMER = "fleet-server-status.timer"
SERVER_STATUS_FRESH_MINUTES = 45  # Muster's freshness window for the report
LINGER_DIR = Path("/var/lib/systemd/linger")
STATUS_FOR_STATE = {
    "current": "OK",
    "absent": "OK",
    "stale": "FAIL",
    "missing": "FAIL",
    "unknown": "WARN",
}
STATE_FOR_STATUS = {"OK": "current", "WARN": "unknown", "FAIL": "missing"}
# Rows a reader leaves out of its verdict:  the seat harness, ~/Code (the human tree) on the Mac, and
# presence checks (`command:`, `tool-file:`, and `catalog:` on the server), whose `current` means only
# "present";  each fleet tool's currency, a missing one included, is on its `tool:` row.
VERDICT_EXCLUDED = ("harness", "human-tree", "presence", "credential-lifecycle")
ROW_FIELDS = ("state", "category", "tool", "installed", "expectedRev", "behindCommits", "reason")
# Owner decision pending (AFC-461):  what "current" means for a vendor CLI.  "latest":  the
# package manager's latest version is the bar, and a tool behind it is stale with the gap shown.
# "skew":  only a Mac/server difference makes it stale;  the gap to latest is still reported.
VENDOR_CURRENCY_POLICY = "latest"

# The tool registry.  One row per command, per host:  "mac" / "server" say whether the host must
# have it (REQUIRED:  absent is `missing`, a FAIL) or may (OPTIONAL:  absent is `absent`,
# informational).  A host that is not named does not check the tool at all.  Latest version, read
# only with the network on:  brew when the command resolves into a Homebrew Cellar, else "npm"
# (`npm view PKG version`), else "github" (the latest release tag, unauthenticated).  Without any,
# latest stays null and the row is current on presence and host skew alone.  "skew": False leaves a
# tool out of the Mac/server comparison.  "version_file" (under HOME) is read instead of running
# the command, for a launcher that updates itself when started.  "version_args" replaces --version.
REQUIRED = "required"
OPTIONAL = "optional"
TOOL_REGISTRY: tuple = (
    # Platform CLIs, one per seat.  CLAUDE and CODEX also work on the server
    # (docs/protocols/fleet-tool-parity.md, Hosts), so only those two are required there.
    {
        "name": "claude",
        "kind": "platform-cli",
        "mac": REQUIRED,
        "server": REQUIRED,
        "npm": "@anthropic-ai/claude-code",
    },
    {
        "name": "codex",
        "kind": "platform-cli",
        "mac": REQUIRED,
        "server": REQUIRED,
        "npm": "@openai/codex",
    },
    {
        "name": "opencode",
        "kind": "platform-cli",
        "mac": REQUIRED,
        "server": OPTIONAL,
        "npm": "@opencode/cli",
    },
    {
        "name": "muse",
        "kind": "platform-cli",
        "mac": REQUIRED,
        "server": OPTIONAL,
        "version_file": ".local/bin/.muse-version",
        "note": "the launcher updates itself when run, so its version file is read instead",
    },
    {"name": "cursor-agent", "kind": "platform-cli", "mac": REQUIRED, "server": OPTIONAL},
    {"name": "grok", "kind": "platform-cli", "mac": REQUIRED, "server": OPTIONAL},
    {"name": "agy", "kind": "platform-cli", "mac": REQUIRED, "server": OPTIONAL},
    {"name": "mcode", "kind": "platform-cli", "mac": REQUIRED, "server": OPTIONAL},
    {"name": "mmx", "kind": "platform-cli", "mac": OPTIONAL, "server": OPTIONAL, "npm": "mmx-cli"},
    {
        "name": "copilot",
        "kind": "platform-cli",
        "mac": OPTIONAL,
        "server": OPTIONAL,
        "npm": "@github/copilot",
    },
    {"name": "fx", "kind": "platform-cli", "mac": REQUIRED, "server": OPTIONAL},
    {"name": "clutch", "kind": "platform-cli", "mac": REQUIRED, "server": OPTIONAL},
    {
        "name": "kimi",
        "kind": "platform-cli",
        "mac": OPTIONAL,
        "server": OPTIONAL,
        "note": "retired seat:  informational only",
    },
    {
        "name": "droid",
        "kind": "platform-cli",
        "mac": OPTIONAL,
        "server": OPTIONAL,
        "note": "no fleet seat:  informational only",
    },
    {
        "name": "gemini",
        "kind": "platform-cli",
        "mac": OPTIONAL,
        "server": OPTIONAL,
        "note": "no fleet seat:  informational only",
    },
    # Dev tools the fleet tools and seats lean on.
    {"name": "gh", "kind": "dev-tool", "mac": REQUIRED, "server": REQUIRED, "github": "cli/cli"},
    {"name": "git", "kind": "dev-tool", "mac": REQUIRED, "server": REQUIRED, "skew": False},
    {"name": "node", "kind": "dev-tool", "mac": REQUIRED, "server": REQUIRED},
    {"name": "npm", "kind": "dev-tool", "mac": REQUIRED, "server": REQUIRED, "npm": "npm"},
    {"name": "pnpm", "kind": "dev-tool", "mac": OPTIONAL, "server": OPTIONAL, "npm": "pnpm"},
    {"name": "python3", "kind": "dev-tool", "mac": REQUIRED, "server": REQUIRED, "skew": False},
    {
        "name": "uv",
        "kind": "dev-tool",
        "mac": OPTIONAL,
        "server": OPTIONAL,
        "github": "astral-sh/uv",
    },
    {"name": "infisical", "kind": "dev-tool", "mac": REQUIRED, "server": REQUIRED},
    {"name": "docker", "kind": "dev-tool", "server": REQUIRED},
    {"name": "jq", "kind": "dev-tool", "mac": REQUIRED, "server": OPTIONAL},
    {"name": "tailscale", "kind": "dev-tool", "mac": REQUIRED, "server": REQUIRED},
    {"name": "wrangler", "kind": "dev-tool", "mac": OPTIONAL, "npm": "wrangler"},
    {"name": "cloudflared", "kind": "dev-tool", "mac": OPTIONAL},
    {
        "name": "minisign",
        "kind": "dev-tool",
        "mac": REQUIRED,
        "server": OPTIONAL,
        "github": "jedisct1/minisign",
        "version_args": ("-v",),
        "note": "verifies signed fleet helpers (docs/protocols/signed-helpers.md)",
    },
    {
        "name": "gitleaks",
        "kind": "dev-tool",
        "mac": REQUIRED,
        "server": REQUIRED,
        "github": "gitleaks/gitleaks",
        "note": "recall contribute scans with it",
    },
    {"name": "xcodegen", "kind": "dev-tool", "mac": OPTIONAL},
)
# Where the registry looks, whatever PATH the caller has (launchd and a forced SSH command both
# start with a short one).  The caller's own PATH is searched after these.
TOOL_PATH_DIRS = (
    "{home}/.local/bin",
    "/root/.local/bin",
    "/home/jay/.local/bin",
    "/opt/homebrew/bin",
    "/opt/homebrew/sbin",
    "/usr/local/bin",
    "/usr/bin",
    "/bin",
    "/usr/sbin",
    "/sbin",
    "/snap/bin",
    "{home}/.npm-global/bin",
    "{home}/.bun/bin",
    "{home}/.cargo/bin",
)
CELLAR_RE = re.compile(r"/(?:opt/homebrew|usr/local|home/linuxbrew/\.linuxbrew)/Cellar/([^/]+)/")
VERSION_RE = re.compile(
    r"(?<![\w.])v?(\d+(?:\.\d+)+)(?:-((?:alpha|beta|rc|pre|preview|dev)[0-9A-Za-z.]*))?",
    re.IGNORECASE,
)
SHA_RE = re.compile(r"^[0-9a-f]{40}$")

# What each Mac installer copies out of the runtime, so a copy can be compared blob by blob with
# main.  `files` are (installed path, repo path);  `trees` are (installed dir, repo dir, recursive):
# recursive mirrors tests/ and __pycache__/ (install-fleet-rag.sh).
COPY_SETS = {
    "recall": {
        "root": "apps/fleet-rag",
        "entry": "recall",
        "files": (
            ("recall", "scripts/recall"),
            ("recall-tunnel", "scripts/recall-tunnel"),
            ("fleet-recall-mcp.py", "scripts/fleet-recall-mcp.py"),
            ("fleet-rag.py", "scripts/fleet-rag.py"),
        ),
        "trees": (("fleet_rag", "scripts/fleet_rag", True),),
        "fix": "bash scripts/install-fleet-rag.sh",
    },
    "fleet-mode": {
        "root": "apps",
        "entry": "fleet-mode",
        "files": (("fleet-mode", "scripts/fleet-mode"), ("FLEET-MODE.md", "docs/FLEET-MODE.md")),
        "trees": (),
        "fix": "copy scripts/fleet-mode and docs/FLEET-MODE.md to ~/apps",
    },
}
# The server's wrappers exec current/<script> (fleet-cli-release.py wrapper_files).
SERVER_WRAPPERS = {
    "simple-chat": "scripts/simple-chat",
    "simple-notes": "scripts/simple-notes",
    "simple-board": "scripts/simple-board",
    "recall": "scripts/recall",
    "lane": "scripts/fleet_lanes/bin/lane",
    "fleet-mode": "scripts/fleet-mode",
    "platform-letter": "scripts/platform-letter",
}
RUNPY = (
    "import sys, runpy; sys.path.insert(0, sys.argv.pop(1)); "
    "runpy.run_module(sys.argv.pop(1), run_name='__main__', alter_sys=True)"
)


def release_policy():
    """scripts/fleet-cli-release.py from the AI-Fleet-Coordinator checkout, or None."""
    if not _RELEASE_POLICY:
        module = None
        repo = find_repo("AI-Fleet-Coordinator")
        path = repo / "scripts/fleet-cli-release.py" if repo else None
        if path and path.exists():
            try:
                import importlib.util

                spec = importlib.util.spec_from_file_location("fleet_cli_release_policy", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            except Exception:
                module = None
        _RELEASE_POLICY.append(module)
    return _RELEASE_POLICY[0]


# The fallback copy of the release's REPO_ONLY:  simple_tools modules that match the shipped pattern but stay
# out of a release (nothing runs them).  A test pins this copy to the release's REPO_ONLY.
SHIPPED_REPO_ONLY = frozenset(
    {
        # Default-off native qualification candidate. Explicit private host staging only;
        # never shipped or loaded by regular fleet CLI sync.
        "scripts/simple_tools/native_candidate/PROVENANCE.md",
        "scripts/simple_tools/native_candidate/QUALIFICATION-PLAN.md",
        "scripts/simple_tools/native_candidate/README.md",
        "scripts/simple_tools/native_candidate/REVISION1113.md",
        "scripts/simple_tools/native_candidate/REVISION1122.md",
        "scripts/simple_tools/native_candidate/REVISION1126.md",
        "scripts/simple_tools/native_candidate/__init__.py",
        "scripts/simple_tools/native_candidate/base-zcode_wake.py",
        "scripts/simple_tools/native_candidate/candidate-dependencies.tar.gz",
        "scripts/simple_tools/native_candidate/candidate-zcode_wake.py",
        "scripts/simple_tools/native_candidate/connection-cleanup1041.json",
        "scripts/simple_tools/native_candidate/dependencies-sha256.json",
        "scripts/simple_tools/native_candidate/extract_assembler.py",
        "scripts/simple_tools/native_candidate/extract_scope.cjs",
        "scripts/simple_tools/native_candidate/extract_source_schemas.cjs",
        "scripts/simple_tools/native_candidate/installed_connection_scope.js",
        "scripts/simple_tools/native_candidate/installed_socket_scope.js",
        "scripts/simple_tools/native_candidate/launcher_actual_package_fixture.py",
        "scripts/simple_tools/native_candidate/native-bridge.patch",
        "scripts/simple_tools/native_candidate/native_assembler.cjs",
        "scripts/simple_tools/native_candidate/native_codec.cjs",
        "scripts/simple_tools/native_candidate/native_consumer.py",
        "scripts/simple_tools/native_candidate/native_custody.py",
        "scripts/simple_tools/native_candidate/native_driver.cjs",
        "scripts/simple_tools/native_candidate/native_evidence.py",
        "scripts/simple_tools/native_candidate/native_flow.cjs",
        "scripts/simple_tools/native_candidate/native_integration.py",
        "scripts/simple_tools/native_candidate/native_path_custody.py",
        "scripts/simple_tools/native_candidate/native_qualification.py",
        "scripts/simple_tools/native_candidate/native_qualification_builder.py",
        "scripts/simple_tools/native_candidate/native_qualification_launch.py",
        "scripts/simple_tools/native_candidate/native_receipts.py",
        "scripts/simple_tools/native_candidate/native_rpc.cjs",
        "scripts/simple_tools/native_candidate/native_schemas.cjs",
        "scripts/simple_tools/native_candidate/native_store.py",
        "scripts/simple_tools/native_candidate/offline_source.json",
        "scripts/simple_tools/native_candidate/prepare_candidate.cjs",
        "scripts/simple_tools/native_candidate/prepare_dependencies.py",
        "scripts/simple_tools/native_candidate/publication-files.json",
        "scripts/simple_tools/native_candidate/schema-full1056.json",
        "scripts/simple_tools/native_candidate/scope-callers1104.json",
        "scripts/simple_tools/native_candidate/scope-provenance.json",
        "scripts/simple_tools/native_candidate/snapshot_fixture.json",
        "scripts/simple_tools/native_candidate/test_assembler.cjs",
        "scripts/simple_tools/native_candidate/test_bridge.py",
        "scripts/simple_tools/native_candidate/test_consumer.py",
        "scripts/simple_tools/native_candidate/test_custody_store.py",
        "scripts/simple_tools/native_candidate/test_failures.py",
        "scripts/simple_tools/native_candidate/test_flow.cjs",
        "scripts/simple_tools/native_candidate/test_host.cjs",
        "scripts/simple_tools/native_candidate/test_integration.py",
        "scripts/simple_tools/native_candidate/test_native.py",
        "scripts/simple_tools/native_candidate/test_packaging.cjs",
        "scripts/simple_tools/native_candidate/test_path_custody.py",
        "scripts/simple_tools/native_candidate/test_qualification.py",
        "scripts/simple_tools/native_candidate/test_qualification_builder.py",
        "scripts/simple_tools/native_candidate/test_receipts.py",
        "scripts/simple_tools/native_candidate/test_router_builder.py",
        "scripts/simple_tools/native_candidate/test_schemas.cjs",
        "scripts/simple_tools/native_candidate/test_scope.cjs",
        "scripts/simple_tools/native_candidate/test_socket_scope.cjs",
        "scripts/simple_tools/native_candidate/verify_provenance.cjs",
        "scripts/simple_tools/native_candidate/wake_router_base.py",
        "scripts/simple_tools/native_candidate/wake_service_base.py",
        "scripts/simple_tools/native_candidate/wire-assembler-exact1045.json",
        "scripts/simple_tools/native_candidate/wire-dependencies1046.json",
        "scripts/simple_tools/native_candidate/wire-helpers1046.json",
        "scripts/simple_tools/native_candidate/zcode_native.py",
        *(
            "scripts/simple_tools/" + name + ".py"
            for name in (
                "clarify",
                "operator_github_client",
                "operator_github_policy",
                "operator_github_secrets",
                "operator_send",
            )
        ),
        "scripts/simple_tools/mcp/fixtures.jsonl",
        # Pinned one-shot host diagnostic, explicitly installed only after review.
        # No fleet CLI imports or runs this launcher.
        "scripts/simple_tools/minimax_supervised_exec.mjs",
        # The thread-registry exporter's node test:  the CI leg and local `node --test` run it from
        # the checkout; nothing installed loads it, so it stays repo-only like the fixtures above.
        "scripts/simple_tools/thread_registry_export.test.mjs",
        "scripts/simple_tools/registry_export_reader.test.mjs",
    }
)


def is_shipped(path: str) -> bool:
    policy = release_policy()
    # shipped_path leaves out the release's repo-only files;  an older release has only allowed_path.
    for name in ("shipped_path", "allowed_path"):
        if policy is not None and callable(getattr(policy, name, None)):
            return bool(getattr(policy, name)(path))
    if path in SHIPPED_REPO_ONLY:
        return False
    return path in SHIPPED_EXACT or bool(
        re.fullmatch(r"scripts/simple_tools/(?:mcp/)?[a-z][a-z0-9_]*\.py", path)
        or path in ("scripts/simple_tools/__init__.py", "scripts/simple_tools/mcp/__init__.py")
    )


# The entry file of each tool the release added with AFC-331, and the modules it cannot run without.
TOOL_FILES = (
    "scripts/recall",
    "scripts/fleet_rag/core.py",
    "scripts/fleet_rag/recall_api.py",
    "scripts/fleet_rag/recall_presentation.py",
    "scripts/fleet_lanes/bin/lane",
    "scripts/fleet_lanes/lane.py",
    "scripts/fleet_lanes/layout.py",
    "scripts/fleet_lanes/placement.py",
    "scripts/fleet-mode",
    "docs/FLEET-MODE.md",
)


def seat_file(seat: str) -> str:
    return seat.replace("-", "_").upper()


def title_case(seat: str) -> str:
    return "-".join(part.capitalize() for part in seat.split("-"))


class Report:
    def __init__(self) -> None:
        self.rows: list[dict] = []
        # WARN rows the owner is told about once, when they first appear (post_notices, AFC-1103).
        self.notices: set[str] = set()

    def add(self, check: str, status: str, detail: str, **fields) -> None:
        """One row.  `check`, `status` and `detail` are the original contract (fleet_config and the
        server's --post read only these);  `fields` adds the AFC-461 ones (state, category, ...)."""
        row = {"check": check, "status": status, "detail": detail}
        row.update(fields)
        self.rows.append(row)

    def row(self, check: str) -> dict | None:
        for row in self.rows:
            if row["check"] == check:
                return row
        return None

    @property
    def failed(self) -> bool:
        return any(r["status"] == "FAIL" and not is_lifecycle_row(r) for r in self.rows)


def git_try(repo: Path, *args: str, runner: Callable = subprocess.run) -> str | None:
    """Stdout of a git command, or None when it fails (so a failure is never read as an empty answer)."""
    try:
        out = runner(
            ["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def git(repo: Path, *args: str, runner: Callable = subprocess.run) -> str:
    return git_try(repo, *args, runner=runner) or ""


def remote_ls_remote(url: str, runner: Callable = subprocess.run) -> str:
    try:
        out = runner(
            ["git", "ls-remote", url, "refs/heads/main"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.split()[0] if out.returncode == 0 and out.stdout.split() else ""


def remote_main_with_source(
    repo: Path, network: bool, runner: Callable = subprocess.run
) -> tuple[str, str]:
    """(sha, source):  "remote" when GitHub answered in this run, "local-ref" for the checkout's own
    origin/main ref, which is never enough to call anything current (AFC-461)."""
    if network:
        line = git(repo, "ls-remote", "origin", "refs/heads/main", runner=runner)
        if line:
            return line.split()[0], "remote"
    sha = git(repo, "rev-parse", "origin/main", runner=runner)
    return sha, ("local-ref" if sha else "")


def remote_main(repo: Path, network: bool, runner: Callable = subprocess.run) -> str:
    return remote_main_with_source(repo, network, runner)[0]


def read_tip(network: bool, runner: Callable = subprocess.run) -> dict:
    """The tip of AFC refs/heads/main on GitHub, read once per run:  the expected revision for every
    fleet tool.  `rev` is None (with `error`) when it was not read, and then nothing is current."""
    expected = {
        "repo": AFC_REMOTE_URL,
        "ref": "refs/heads/main",
        "source": "git ls-remote",
        "rev": None,
        "readAt": None,
        "error": None,
    }
    if not network:
        expected["error"] = "not read (--no-network)"
        return expected
    try:
        out = runner(
            ["git", "ls-remote", AFC_REMOTE_URL, "refs/heads/main"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        expected["error"] = f"git ls-remote failed ({type(exc).__name__})"
        return expected
    first = (out.stdout or "").split()
    if out.returncode != 0 or not first or not SHA_RE.match(first[0]):
        expected["error"] = f"git ls-remote failed (exit {out.returncode})"
        return expected
    expected["rev"] = first[0]
    expected["readAt"] = utc_now()
    return expected


def utc_now(clock: Callable = time.time) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock()))


def host_kind() -> str:
    """ "mac" or "server":  which half of the fleet this doctor is reporting for."""
    return "mac" if sys.platform == "darwin" else "server"


def short(sha: str | None) -> str:
    return sha[:7] if sha else "?"


def runtime_fields(rt: dict, reason: str) -> dict:
    """A tool that runs straight from the runtime is exactly as current as the runtime."""
    return {
        "state": rt["state"],
        "installed": rt.get("head"),
        "expectedRev": rt.get("tip"),
        "behindCommits": rt.get("behind"),
        "grace": rt.get("grace"),
        "reason": reason + ("" if rt["state"] == "current" else ";  " + (rt.get("reason") or "")),
    }


def git_has_commit(repo: Path, sha: str, runner: Callable = subprocess.run) -> bool:
    return git_try(repo, "cat-file", "-e", sha + "^{commit}", runner=runner) is not None


def commits_between(
    repo: Path, old: str, new: str, runner: Callable = subprocess.run
) -> int | None:
    """How many commits `old` is behind `new`, or None when either is not in the object store."""
    if not (git_has_commit(repo, old, runner) and git_has_commit(repo, new, runner)):
        return None
    out = git_try(repo, "rev-list", "--count", f"{old}..{new}", runner=runner)
    return int(out) if out and out.isdigit() else None


def _resolve_root(candidate: str) -> Path:
    """A root named in the environment, read the way the fleet reads one.

    `~` is expanded against the doctor's home and a relative path is joined onto
    it, never onto the working directory, so a host that names a root resolves it
    the same way `fleet_lanes/server_working_dirs.py` and `fleet_lanes/layout.py`
    resolve one.
    """
    raw = candidate.strip()
    if raw == "~":
        return HOME
    if raw.startswith("~/"):
        return HOME / raw[2:]
    path = Path(raw).expanduser()
    return path if path.is_absolute() else HOME / path


def code_roots() -> list[Path]:
    """Where the integration checkouts live, most specific first.

    A root the caller configured wins, because that is the root the rest of the
    fleet resolves.  Then the volume the host names, then the server paths that
    carry the trees today, and the copy under the home last.  The owner removed
    the /root aliases on 2026-10-25, so a host that names no root and keeps no
    alias has no tree, and the doctor says so instead of reporting a checkout
    it never found.

    Every candidate is returned, safe or not, because the "no checkout" warning
    has to name the roots that were searched.  `find_repo` is where a root
    another user can write is dropped before anything is run from it.
    """
    roots: list[Path] = []
    configured = (os.environ.get("FLEET_CODE_ROOT") or "").strip()
    if configured:
        roots.append(_resolve_root(configured))
    volume = (os.environ.get("FLEET_SERVER_VOLUME") or "").strip()
    if volume:
        roots.append(_resolve_root(volume) / "Code")
    roots.extend(SERVER_CODE_ROOTS)
    roots.append(HOME / "Code")
    ordered: list[Path] = []
    for root in roots:
        if root not in ordered:
            ordered.append(root)
    return ordered


def find_repo(name: str, euid: int | None = None) -> Path | None:
    """The checkout of `name` under the first root that holds one.

    Run as root, a root another user can write is skipped (see `dir_is_root_safe`),
    so the doctor never runs a git command or a checkout's code as root out of a
    tree it does not trust.  Every checkout the doctor reads reaches it through
    here, so the check covers `release_policy` and `check_checkouts` alike.
    """
    as_root = (os.geteuid() if euid is None else euid) == 0
    for root in code_roots():
        if as_root and not dir_is_root_safe(str(root)):
            continue
        if (root / name / ".git").exists():
            return root / name
    return None


def read_json_file(path: Path, limit: int = 2 * 1024 * 1024) -> dict | None:
    """A JSON object from a small local file, or None when it is absent, too big or malformed."""
    try:
        if path.stat().st_size > limit:
            return None
        data = json.loads(path.read_text())
    # RecursionError:  a file of nested brackets within the size limit is malformed too, and must
    # never crash the doctor (the server's --json would then print nothing for the Mac).
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


# Credential lifecycle reads only a dedicated metadata receipt, never credential files.
# Scope is explicit while deployment-to-grant receipts are being reconciled.
LIFECYCLE_TARGETS = {
    "mac": ("fleet-share-reader",),
    "server": (
        "rag-linear-reader",
        "hosted-recall-reader",
        "hosted-tools-reader",
        "hosted-tools-writer",
        "git-relay-owner-reader",
        "git-relay-apps-reader",
        "git-relay-service-reader",
        "git-relay-tools-reader",
    ),
}
LIFECYCLE_PREFIX = "credential-lifecycle:"
LIFECYCLE_PATHS = {
    "mac": Path("/Library/Application Support/Fleet Tools/credential-lifecycle.json"),
    "server": Path("/var/lib/fleet-tools/credential-lifecycle.json"),
}
# No deployed writer has been verified. Enable a host only after independently establishing
# the producer's identity, reserved UID, and its binding to fresh, value-free grant evidence.
# Verify the deployed path has no ACL granting modification to other identities.
# Never derive this pin from a receipt, environment variable, or command-line argument.
LIFECYCLE_WRITER_UIDS: dict[str, int] = {}
LIFECYCLE_MAX_BYTES = 16 * 1024
LIFECYCLE_MAX_AGE = 24 * 60 * 60
LIFECYCLE_WARN_BEFORE = 30 * 24 * 60 * 60


def is_lifecycle_row(row: dict) -> bool:
    return row["check"].startswith(LIFECYCLE_PREFIX)


def unique_receipt_fields(pairs: list) -> dict:
    fields: dict = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("duplicate receipt field")
        fields[key] = value
    return fields


def read_private_metadata(
    path: Path, writer_uid: int | None, limit: int = LIFECYCLE_MAX_BYTES
) -> dict | None:
    """Read an allowlisted writer's bounded receipt through a protected directory chain."""
    if (
        type(writer_uid) is not int
        or writer_uid < 0
        or not path.is_absolute()
        or ".." in path.parts
    ):
        return None
    directory = None
    descriptor = None
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        directory = os.open(path.anchor, flags)
        for component in path.parts[1:-1]:
            info = os.fstat(directory)
            if info.st_uid not in (0, writer_uid) or info.st_mode & 0o022:
                return None
            child = os.open(component, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        info = os.fstat(directory)
        if info.st_uid not in (0, writer_uid) or info.st_mode & 0o022:
            return None
        descriptor = os.open(
            path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory
        )
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != writer_uid
            or info.st_nlink != 1
            or info.st_mode & 0o027
            or info.st_size > limit
        ):
            return None
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            return None
        obj = json.loads(raw, object_pairs_hook=unique_receipt_fields)
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError, RecursionError):
        return None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if directory is not None:
            os.close(directory)


def evaluate_credential_lifecycle(row, now: float) -> tuple[str, str, str]:
    """Return fixed status/state/reason strings. Never copy a receipt field to output."""
    unknown = ("WARN", "unknown")
    if not isinstance(row, dict):
        return (*unknown, "active grant not verified")
    observed = row.get("checkedAt")
    if type(observed) is not int or not (0 < observed <= now):
        return (*unknown, "verification time missing or invalid")
    if now - observed > LIFECYCLE_MAX_AGE:
        return (*unknown, "credential evidence is stale")
    binding = row.get("bindingStatus")
    if binding == "missing":
        return ("FAIL", "stale", "expected binding missing")
    if binding == "wrong_scope":
        return ("FAIL", "stale", "verified grant scope does not match binding")
    if binding != "matched":
        return (*unknown, "binding and scope not verified")
    if row.get("activeGrantVerified") is not True:
        return (*unknown, "active grant not verified")
    classification = row.get("expiryKind")
    expires = row.get("expiresAt")
    if classification == "finite":
        if type(expires) is not int or expires <= 0:
            return (*unknown, "finite expiry missing or invalid")
        if expires <= now:
            return ("FAIL", "stale", "verified grant expired")
    elif classification != "no_expiry" or "expiresAt" not in row or expires is not None:
        return (*unknown, "expiry not verified")
    use = row.get("lastUse")
    use_at = row.get("lastUseAt")
    use_is_current = (
        type(use_at) is int and 0 < use_at <= observed and now - use_at <= LIFECYCLE_MAX_AGE
    )
    if use == "failed" and use_is_current:
        return ("FAIL", "stale", "verified credential use failed")
    if classification == "finite" and expires - now <= LIFECYCLE_WARN_BEFORE:
        return ("WARN", "stale", "verified grant expires within 30 days")
    if use != "ok" or not use_is_current:
        return (*unknown, "credential use not verified")
    return (
        "OK",
        "current",
        "verified grant works; "
        + (
            "explicitly non-expiring"
            if classification == "no_expiry"
            else "expiry outside warning window"
        ),
    )


def check_credential_lifecycle(report: Report, host: str, path: Path, now=None) -> None:
    writer_uid = LIFECYCLE_WRITER_UIDS.get(host)
    document = read_private_metadata(path, writer_uid) if writer_uid is not None else None
    rows = None
    if (
        document
        and type(document.get("schemaVersion")) is int
        and document["schemaVersion"] == 1
        and document.get("hostRole") == host
    ):
        rows = document.get("checks")
    moment = time.time() if now is None else now
    for target in LIFECYCLE_TARGETS.get(host, ()):
        item = rows.get(target) if isinstance(rows, dict) else None
        status, state, reason = evaluate_credential_lifecycle(item, moment)
        report.add(
            f"{LIFECYCLE_PREFIX}{target}",
            status,
            reason,
            state=state,
            category="credential-lifecycle",
            reason=reason,
        )


def parse_utc(text) -> float | None:
    try:
        return float(calendar.timegm(time.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ")))
    except (TypeError, ValueError, OverflowError):
        return None


def systemd_timer(
    unit: str, runner: Callable = subprocess.run, clock: Callable = time.time
) -> dict | None:
    """What systemd says about a timer, or None when systemctl could not answer.

    A timer's LastTriggerUSec only moves when the timer itself fires.  The service is also
    started by hand and by GitHub on each merge, and those runs never touch it, so a service
    that ran a minute ago can sit behind a timer that "last fired" hours back.  The last run is
    the later of the timer's trigger and the paired service's start.
    """
    service = unit[: -len(".timer")] + ".service" if unit.endswith(".timer") else None
    try:
        out = runner(
            [
                "systemctl",
                "show",
                "--timestamp=unix",
                "-p",
                "LoadState,ActiveState,LastTriggerUSec,NextElapseUSecRealtime,ExecMainStartTimestamp",
                *([unit, service] if service else [unit]),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    # The timer's block comes first, so its LoadState and ActiveState are the first seen.
    props: dict = {}
    stamps = []
    for line in (out.stdout or "").splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key in ("LastTriggerUSec", "ExecMainStartTimestamp"):
            match = re.match(r"@(\d+)", value)
            if match:
                stamps.append(int(match.group(1)))
        else:
            props.setdefault(key, value)
    if "LoadState" not in props:
        return None
    last = max(stamps) if stamps else None
    return {
        "unit": unit,
        "loadState": props.get("LoadState"),
        "activeState": props.get("ActiveState"),
        "lastTrigger": last,
        "minutesSince": int((clock() - last) // 60) if last else None,
    }


def timer_on_schedule(timer: dict | None) -> tuple[bool, str]:
    """(on schedule, why not):  loaded, active, and fired within GRACE_MINUTES."""
    if timer is None:
        return False, "systemctl could not report the timer"
    unit = timer["unit"]
    if timer.get("loadState") == "not-found":
        return False, f"{unit} is not installed"
    if timer.get("activeState") != "active":
        return False, f"{unit} is {timer.get('activeState') or 'not active'}"
    minutes = timer.get("minutesSince")
    if minutes is None:
        return False, f"{unit} has not fired yet"
    if minutes > GRACE_MINUTES:
        return False, f"{unit} last fired {minutes} minutes ago"
    return True, f"{unit} fired {minutes} minutes ago"


def check_server_timers(report: Report, runner: Callable = subprocess.run) -> dict:
    """The jobs that keep the server current and run this doctor there (`updater:<unit>`)."""
    timers = {}
    for unit in SERVER_TIMERS:
        timer = systemd_timer(unit, runner)
        timers[unit] = timer
        ok, why = timer_on_schedule(timer)
        check = f"updater:{unit}"
        fields = {"category": "fleet-tool", "tool": None, "reason": why}
        if timer is None:
            report.add(check, "WARN", why, state="unknown", **fields)
        elif timer.get("loadState") == "not-found":
            report.add(
                check, "FAIL", f"{why}:  the server has no such timer", state="missing", **fields
            )
        elif ok:
            report.add(check, "OK", f"active;  {why}", state="current", **fields)
        elif timer.get("minutesSince") is None and timer.get("activeState") == "active":
            report.add(check, "WARN", why, state="unknown", **fields)
        else:
            report.add(check, "FAIL", why, state="stale", **fields)
    return timers


def current_user() -> str | None:
    try:
        import pwd

        return pwd.getpwuid(os.geteuid()).pw_name
    except (ImportError, KeyError, OSError):
        return None


def check_server_status_timer(
    report: Report,
    path: Path | None = None,
    clock: Callable = time.time,
    user: str | None = None,
    linger_dir: Path | None = None,
) -> None:
    """The collector's user timer (`updater:fleet-server-status.timer`), judged by what it leaves:
    a report written within Muster's window, and linger on for this user so the timer keeps
    running with nobody logged in.  No report in this HOME is `absent`:  the doctor also runs as
    a user that does not collect."""
    path = path or (HOME / SERVER_STATUS_RELATIVE)
    user = user or current_user() or "this user"
    linger = (linger_dir or LINGER_DIR) / user
    check = f"updater:{SERVER_STATUS_TIMER}"
    fields = {"category": "fleet-tool", "tool": None}
    no_linger = (
        f"linger is off for {user}, so the user timer stops when the last session closes:"
        f"  run loginctl enable-linger {user}"
    )
    if not path.exists():
        why = f"no server status report under this HOME ({SERVER_STATUS_TIMER} is not installed for {user})"
        report.add(check, "OK", why, state="absent", reason=why, **fields)
        return
    status = read_server_status(path)
    stamp = parse_utc(status.get("generatedAt")) if status else None
    if stamp is None:
        why = "the server status report is unreadable or has no generatedAt"
        report.add(check, "FAIL", why, state="stale", reason=why, **fields)
        return
    minutes = max(0, int((clock() - stamp) // 60))
    lingering = linger.exists()
    if minutes > SERVER_STATUS_FRESH_MINUTES:
        why = f"the server status report was written {minutes} minutes ago"
        if not lingering:
            why += f";  {no_linger}"
        report.add(check, "FAIL", why, state="stale", reason=why, **fields)
    elif not lingering:
        why = f"report written {minutes} minutes ago, but {no_linger}"
        report.add(check, "WARN", why, state="unknown", reason=why, **fields)
    else:
        why = f"report written {minutes} minutes ago;  linger is on for {user}"
        report.add(check, "OK", why, state="current", reason=why, **fields)


def read_git_runtime_state(path: Path) -> dict:
    """Read the updater's bounded, same-user state file without following its final path component."""
    limit = 2 * 1024 * 1024
    try:
        with open(
            path,
            "rb",
            opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK),
        ) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > limit:
                return {}
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            return {}
        state = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(state, dict):
        return {}
    for key in ("commit", "previous", "bad"):
        value = state.get(key)
        if value is not None and (
            not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value)
        ):
            return {}
    return state


def check_git_runtime(
    report: Report,
    checkout: Path,
    network: bool,
    runner: Callable = subprocess.run,
    expected: dict | None = None,
) -> dict:
    """Check that `current` points to a clean server checkout at the validated tip."""
    expected = expected if expected is not None else read_tip(network, runner)
    with ExitStack() as opened:
        try:
            runtime = os.open(RUNTIME, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            opened.callback(os.close, runtime)
            info = os.fstat(runtime)
            if info.st_uid != os.getuid() or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise OSError("unsafe runtime directory")
            lock = os.open(
                "update.lock",
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=runtime,
            )
            opened.callback(os.close, lock)
            info = os.fstat(lock)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                raise OSError("unsafe updater lock")
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            why = "the server runtime updater is active"
        except OSError:
            why = "the server runtime updater lock is unavailable"
        else:
            return check_locked_git_runtime(report, checkout, runner, expected)

    tip = expected.get("rev")
    report.add(
        "runtime",
        "WARN",
        why,
        state="unknown",
        category="fleet-tool",
        tool=None,
        installed=None,
        expectedRev=tip,
        behindCommits=None,
        grace=None,
        reason=why,
    )
    return {
        "head": None,
        "tip": tip,
        "behind": None,
        "grace": None,
        "state": "unknown",
        "status": "WARN",
        "reason": why,
    }


def check_locked_git_runtime(
    report: Report, checkout: Path, runner: Callable, expected: dict
) -> dict:
    """Observe the checkout and receipt while the updater cannot move either."""

    def local_git(argv, **kwargs):
        # A partial clone must not fetch objects while holding the updater lock.
        return runner(argv, env={**os.environ, "GIT_ALLOW_PROTOCOL": ""}, **kwargs)

    tip = expected.get("rev")
    symlinked_checkout = checkout.is_symlink()
    head = None if symlinked_checkout else git_try(checkout, "rev-parse", "HEAD", runner=local_git)
    rt = {"head": head or None, "tip": tip, "behind": None, "grace": None}
    fields = {"category": "fleet-tool", "tool": None, "installed": head or None, "expectedRev": tip}

    def finish(status: str, detail: str, row_state: str, reason: str) -> dict:
        rt.update(state=row_state, status=status, reason=reason)
        report.add(
            "runtime",
            status,
            detail,
            state=row_state,
            behindCommits=rt["behind"],
            grace=rt["grace"],
            reason=reason,
            **fields,
        )
        return rt

    if symlinked_checkout:
        why = "the server runtime checkout is a symlink"
        return finish("FAIL", why, "stale", why)
    if not head:
        return finish("WARN", f"cannot read HEAD in {checkout}", "unknown", "git rev-parse failed")
    try:
        target = os.readlink(RUNTIME / "current")
    except OSError:
        target = None
    if target not in ("repo", str(checkout)):
        why = "the current runtime link does not point directly to repo"
        return finish("FAIL", why, "stale", why)
    if not tip:
        why = f"the tip of main was not read ({expected.get('error')})"
        return finish("WARN", f"running from git at {short(head)};  {why}", "unknown", why)
    state = read_git_runtime_state(RUNTIME / "git-state.json")
    bad = state.get("bad") == tip
    if head == tip:
        if bad:
            why = f"the updater marked active commit {short(head)} as bad"
            return finish("FAIL", why, "stale", why)
        if state.get("commit") != head:
            why = f"the updater has no matching validation receipt for active commit {short(head)}"
            return finish("FAIL", why, "stale", why)
        tracked = git_try(
            checkout,
            "--no-optional-locks",
            "status",
            "--porcelain",
            "--untracked-files=no",
            runner=local_git,
        )
        if tracked is None:
            why = f"git status failed for the active checkout at {short(head)}"
            return finish("WARN", why, "unknown", why)
        if tracked:
            why = f"the active checkout at {short(head)} has tracked changes"
            return finish("FAIL", why, "stale", why)
        return finish(
            "OK", f"running from git at the tip of main {short(tip)}", "current", "at the tip"
        )
    rt["behind"] = commits_between(checkout, head, tip, local_git)
    count = "count unknown" if rt["behind"] is None else f"{rt['behind']} commits behind"
    on_schedule, timer_why = timer_on_schedule(systemd_timer(SERVER_TIMERS[0], runner))
    reasons = []
    if bad:
        reason = (
            "was rolled back"
            if state.get("bad_reason") == "rolled_back"
            else "failed the smoke test"
        )
        reasons.append(f"main {short(tip)} {reason} and is skipped until main moves")
    if not on_schedule:
        reasons.append(timer_why)
    rt["grace"] = on_schedule and not bad
    if rt["grace"]:
        why = f"behind within grace:  {timer_why}, so the next update moves it"
        return finish(
            "WARN",
            f"running from git at {short(head)}, main {short(tip)} ({count}):  {why}",
            "stale",
            why,
        )
    why = ";  ".join(reasons)
    return finish(
        "FAIL",
        f"running from git at {short(head)}, main {short(tip)} ({count}):  {why}:  run systemctl start fleet-cli-git-update",
        "stale",
        why,
    )


def launchd_job(label: str, runner: Callable = subprocess.run) -> dict | None:
    """launchctl's view of a LaunchAgent in this user's GUI domain, or None when launchctl failed."""
    try:
        out = runner(
            ["launchctl", "print", f"gui/{os.getuid()}/{label}"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return {"label": label, "loaded": False}
    top = {}
    for line in (out.stdout or "").splitlines():
        match = re.match(r"^\t([a-z][a-z ]*?) = (.*)$", line)
        if match and match.group(1) not in top:
            top[match.group(1)] = match.group(2).strip()
    runs = top.get("runs", "")
    return {
        "label": label,
        "loaded": True,
        "runs": int(runs) if runs.isdigit() else None,
        "lastExit": top.get("last exit code"),
        "state": top.get("state"),
    }


def previous_host(previous: dict | None, host: str) -> dict:
    """This host's document from the previous combined report, or {}."""
    for doc in (previous or {}).get("hosts") or []:
        if isinstance(doc, dict) and doc.get("host") == host:
            return doc
    return {}


def check_mac_updater(
    report: Report,
    runner: Callable = subprocess.run,
    previous: dict | None = None,
    clock: Callable = time.time,
) -> dict:
    """com.jay.simple-tools-runtime-sync:  loaded, not paused, exiting cleanly, and still being started
    (its launchd run counter moved since the previous report)."""
    job = launchd_job(MAC_UPDATER_LABEL, runner) or {"label": MAC_UPDATER_LABEL, "loaded": None}
    prev = previous_host(previous, "mac")
    prev_runs = (prev.get("updater") or {}).get("runs")
    prev_at = parse_utc((previous or {}).get("generatedAt"))
    # Two runs of the 120-second job, and a margin, must fit between the reports to judge the counter.
    judged = prev_at is not None and clock() - prev_at >= 270 and isinstance(prev_runs, int)
    runs = job.get("runs")
    advanced = (runs != prev_runs) if (judged and runs is not None) else None
    paused = (HOME / MAC_UPDATER_STATE / "runtime-sync.pause").exists()
    info = dict(job, paused=paused, previousRuns=prev_runs, advanced=advanced)
    check = f"updater:{MAC_UPDATER_LABEL}"
    fields = {"category": "fleet-tool", "tool": None}
    clean = job.get("lastExit") in (None, "0", "(never exited)")
    if job.get("loaded") is None:
        why = "launchctl print failed"
        report.add(check, "WARN", why, state="unknown", reason=why, **fields)
    elif not job["loaded"]:
        why = "the LaunchAgent is not loaded"
        report.add(
            check,
            "FAIL",
            f"{why}:  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/{MAC_UPDATER_LABEL}.plist",
            state="missing",
            reason=why,
            **fields,
        )
    elif paused:
        why = f"paused by ~/{MAC_UPDATER_STATE}/runtime-sync.pause"
        report.add(
            check, "FAIL", f"{why} (remove it to resume)", state="stale", reason=why, **fields
        )
    elif not clean:
        why = f"its last run exited {job.get('lastExit')}"
        report.add(
            check,
            "FAIL",
            f"{why}:  see {MAC_UPDATER_LOG}",
            state="stale",
            reason=why,
            **fields,
        )
    elif advanced is False:
        why = f"its run counter is still {runs} since the previous report:  launchd is not starting it"
        report.add(check, "FAIL", why, state="stale", reason=why, **fields)
    elif advanced is None:
        why = f"{runs} runs;  no previous report old enough to show the counter moving"
        report.add(check, "WARN", why, state="unknown", reason=why, **fields)
    else:
        why = f"loaded, {runs} runs (was {prev_runs}), last exit 0"
        report.add(check, "OK", why, state="current", reason=why, **fields)
    return info


def check_mac_runtime(
    report: Report,
    runner: Callable = subprocess.run,
    expected: dict | None = None,
    updater: dict | None = None,
    previous: dict | None = None,
) -> dict:
    """The Mac's managed runtime (simple-chat, board, and the source of every Mac copy) against the tip.

    Behind is amber only while the updater is healthy and has not yet had its chance:  it is loaded,
    not paused, exits cleanly, its run counter moved, the worktree has no tracked changes, and this
    runtime was not already behind the same tip in the previous report.  A tip that failed the
    updater's smoke test is amber too:  the updater waits for main to move.  The runtime shares its
    object store with ~/Code and every lane, so "the tip is already fetched" cannot tell whether
    the updater has seen it, and is not used."""
    expected = expected or {}
    updater = updater or {}
    tip = expected.get("rev")
    head = git_try(MAC_RUNTIME, "rev-parse", "HEAD", runner=runner) or ""
    rt = {"head": head or None, "tip": tip, "behind": None, "grace": None}
    fields = {"category": "fleet-tool", "tool": None, "installed": head or None, "expectedRev": tip}

    def finish(status: str, detail: str, row_state: str, reason: str) -> dict:
        rt.update(state=row_state, status=status, reason=reason)
        report.add(
            "runtime",
            status,
            detail,
            state=row_state,
            behindCommits=rt["behind"],
            grace=rt["grace"],
            reason=reason,
            **fields,
        )
        return rt

    if not head:
        return finish(
            "WARN", f"cannot read HEAD in {MAC_RUNTIME}", "unknown", "git rev-parse failed"
        )
    if not tip:
        why = f"the tip of main was not read ({expected.get('error') or 'no expected revision'})"
        return finish("WARN", f"runtime at {short(head)};  {why}", "unknown", why)
    if head == tip:
        return finish("OK", f"runtime at the tip of main {short(tip)}", "current", "at the tip")
    rt["behind"] = commits_between(MAC_RUNTIME, head, tip, runner)
    count = "count unknown" if rt["behind"] is None else f"{rt['behind']} commits behind"
    blocking = []
    if updater.get("paused"):
        blocking.append(f"the updater is paused (~/{MAC_UPDATER_STATE}/runtime-sync.pause)")
    tracked = git_try(MAC_RUNTIME, "status", "--porcelain", "--untracked-files=no", runner=runner)
    if tracked:
        blocking.append("tracked changes in the runtime block the updater")
    if updater.get("loaded") is False:
        blocking.append(f"{MAC_UPDATER_LABEL} is not loaded")
    elif updater.get("lastExit") not in (None, "0", "(never exited)"):
        blocking.append(f"the updater's last run exited {updater.get('lastExit')}")
    if updater.get("advanced") is False:
        blocking.append("the updater's run counter has not moved since the previous report")
    try:
        bad = (HOME / MAC_UPDATER_STATE / "runtime-sync.bad-sha").read_text().strip()
    except OSError:
        bad = ""
    prev_rt = next(
        (
            r
            for r in previous_host(previous, "mac").get("checks") or []
            if isinstance(r, dict) and r.get("check") == "runtime"
        ),
        {},
    )
    same_as_before = (
        prev_rt.get("state") == "stale"
        and prev_rt.get("installed") == head
        and prev_rt.get("expectedRev") == tip
    )
    # `grace` is True only on evidence that the updater will catch up, False on evidence that it
    # will not, and None when this run cannot tell (no previous report old enough to judge the
    # run counter, as on a first run):  that is amber, never red, and never a claimed grace.
    if blocking:
        rt["grace"], why = False, ";  ".join(blocking)
    elif bad and bad == tip:
        rt["grace"], why = (
            True,
            f"main {short(tip)} failed the runtime smoke test;  the updater waits for main to move",
        )
    elif updater.get("advanced") is None:
        # Not judged yet, so a "same tip as before" from a report minutes old is no evidence either.
        rt["grace"], why = (
            None,
            "behind;  no previous report old enough to show whether the updater is moving",
        )
    elif same_as_before:
        rt["grace"], why = False, "still behind the same tip as in the previous report"
    elif updater.get("advanced"):
        rt["grace"], why = (
            True,
            "behind within grace:  the updater is running and moves it within 2 minutes",
        )
    else:
        rt["grace"], why = False, "no previous report shows the updater moving"
    status = "FAIL" if rt["grace"] is False else "WARN"
    return finish(
        status, f"runtime at {short(head)}, main {short(tip)} ({count}):  {why}", "stale", why
    )


def _ago_words(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 120:
        return f"{minutes} minutes"
    hours = minutes // 60
    return f"{hours} hours" if hours < 48 else f"{hours // 24} days"


def check_app_deployments(
    report: Report,
    network: bool,
    runner: Callable = subprocess.run,
    previous: dict | None = None,
    clock: Callable = time.time,
) -> None:
    """One `app-updater:<App>` row per Mac app deployment in APP_DEPLOYMENTS (AFC-968).

    Red when the job that moves the deployment is not loaded or its last run failed, when its pause
    file is older than APP_PAUSE_GRACE_HOURS, when the deployment is behind main with a blocker the
    updater will not clear on its own (tracked changes, an untracked file where the updater counts
    one, a merge in progress), or when it has sat behind the same main for APP_STALL_MINUTES with no
    blocker found.  Amber inside those windows, when main was not read from GitHub, and when main is
    the commit the updater already rolled back.  Current only at main read from GitHub in this run.
    The row's `behindSince` carries the stall window across runs.  Read-only:  nothing is moved."""
    now = clock()
    prev_rows = {
        r.get("check"): r
        for r in previous_host(previous, "mac").get("checks") or []
        if isinstance(r, dict)
    }
    for spec in APP_DEPLOYMENTS:
        app_deployment_row(report, spec, network, runner, prev_rows, now)


def app_deployment_row(
    report: Report,
    spec: dict,
    network: bool,
    runner: Callable,
    prev_rows: dict,
    now: float,
) -> None:
    """The `app-updater:<App>` row for one APP_DEPLOYMENTS entry (see check_app_deployments)."""
    check = f"app-updater:{spec['app']}"
    label = spec["label"]
    fields = {"category": "service", "tool": None}
    if spec.get("checkout"):
        repo = HOME / spec["checkout"]
        # The same gate find_repo applies:  as root, never run git (and so a repo-local hook or
        # fsmonitor) in a tree another user can write.
        if os.geteuid() == 0 and not dir_is_root_safe(str(repo)):
            why = f"{repo} is writable by another user, so it is not read as root"
            report.add(check, "WARN", why, state="unknown", reason=why, **fields)
            return
    else:
        repo = find_repo(spec["repo"])
    if repo is None or not (repo / ".git").exists():
        why = "no deployment checkout on this Mac"
        report.add(check, "WARN", why, state="unknown", reason=why, **fields)
        return
    job = launchd_job(label, runner)
    head = git_try(repo, "rev-parse", "HEAD", runner=runner) or ""
    main, source = remote_main_with_source(repo, network, runner)
    behind = ahead = None
    if head and main and head != main:
        behind = commits_between(repo, head, main, runner)
        # Commits the deployment has that main does not:  ahead or diverged, which neither updater
        # moves (a fast-forward cannot), so it is a blocker and never a stall to wait out.
        ahead = commits_between(repo, main, head, runner)
    prev = prev_rows.get(check) or {}
    since = None
    if head and main and head != main:
        carried = parse_utc(prev.get("behindSince"))
        same = prev.get("installed") == head and prev.get("expectedRev") == main
        since = carried if (same and carried is not None and carried <= now) else now
    fields.update(
        installed=head or None,
        expectedRev=main or None,
        behindCommits=behind,
        behindSince=utc_now(lambda: since) if since is not None else None,
        label=label,
    )
    where = ""
    if since is not None:
        counts = []
        if behind:
            counts.append(f"{behind} commits behind")
        if ahead:
            counts.append(f"{ahead} commits main does not have")
        count = f" ({', '.join(counts)})" if counts else ""
        where = f"{repo} at {short(head)}, main {short(main)}{count}"

    def add(status: str, row_state: str, why: str) -> None:
        detail = why + (f";  {where}" if where else "")
        report.add(check, status, detail, state=row_state, reason=why, **fields)

    pause = HOME / spec["pause"] if spec.get("pause") else None
    try:
        paused_at = pause.stat().st_mtime if pause is not None else None
    except OSError:
        paused_at = None
    if job is not None and job.get("loaded") is False:
        add("FAIL", "missing", f"{label} is not loaded")
        return
    if paused_at is not None:
        age = max(0.0, now - paused_at)
        when = time.strftime("%b %d", time.localtime(paused_at))
        why = f"paused by ~/{spec['pause']} since {when} ({_ago_words(age)});  remove it to resume"
        add("FAIL" if age >= APP_PAUSE_GRACE_HOURS * 3600 else "WARN", "stale", why)
        return
    if job is None:
        # launchctl did not answer:  the job's state is unknown, never a pass.
        add("WARN", "unknown", "launchctl print failed")
        return
    if job.get("lastExit") not in (None, "0", "(never exited)"):
        add("FAIL", "stale", f"{label} last exited {job.get('lastExit')}:  see {spec['log']}")
        return
    if not head:
        add("WARN", "unknown", f"cannot read HEAD in {repo}")
        return
    if not main:
        add("WARN", "unknown", "main was not read")
        return
    if source != "remote":
        # Only the checkout's own origin/main ref was read (AFC-461):  never current, and never a
        # stall or a blocker verdict against a main this run did not see.
        add("WARN", "unknown", f"GitHub was not read in this run (local origin/main {short(main)})")
        return
    if head == main:
        add("OK", "current", f"at main {short(main)}")
        return
    blocking = []
    if ahead:
        blocking.append(
            f"the deployment has {ahead} commit{'s' if ahead != 1 else ''} main does not"
            " (ahead or diverged), so the updater cannot fast-forward it"
        )
    # Clutch's updater resets mode-only drift (npm ci's chmod) itself, so only content counts there.
    mode = ("-c", "core.fileMode=false") if spec.get("modeOnlyClears") else ()
    tracked = git_try(repo, *mode, "status", "--porcelain", "--untracked-files=no", runner=runner)
    if tracked:
        blocking.append("tracked changes block the updater")
    if spec.get("untrackedBlocks"):
        listing = (
            git_try(repo, "status", "--porcelain", "--untracked-files=all", runner=runner) or ""
        )
        loose = [line[3:] for line in listing.splitlines() if line.startswith("?? ")]
        if loose:
            blocking.append(
                f"{len(loose)} untracked file{'s block' if len(loose) != 1 else ' blocks'} the updater"
                f" ({', '.join(loose[:2])}{' and more' if len(loose) > 2 else ''})"
            )
    if (repo / ".git/MERGE_HEAD").exists() or (repo / ".git/rebase-merge").exists():
        blocking.append("a merge or rebase is in progress")
    try:
        bad = (HOME / spec["badSha"]).read_text().strip() if spec.get("badSha") else ""
    except OSError:
        bad = ""
    stuck = now - since
    if blocking:
        add("FAIL", "stale", ";  ".join(blocking) + f":  see {spec['log']}")
    elif bad and bad == main:
        add(
            "WARN",
            "stale",
            f"main {short(main)} failed the updater's checks and was rolled back;  it waits for main to move",
        )
    elif stuck >= APP_STALL_MINUTES * 60:
        add(
            "FAIL",
            "stale",
            f"behind the same main for {_ago_words(stuck)} with no blocker found:  see {spec['log']}",
        )
    else:
        add(
            "WARN",
            "stale",
            f"behind for {_ago_words(stuck)};  red after {APP_STALL_MINUTES} minutes behind the same main",
        )


def check_runtime(
    report: Report,
    network: bool,
    runner: Callable = subprocess.run,
    expected: dict | None = None,
    updater: dict | None = None,
    previous: dict | None = None,
) -> dict:
    checkout = RUNTIME / "repo"
    if checkout.is_symlink() or (checkout / ".git").exists():
        return check_git_runtime(report, checkout, network, runner, expected)
    # The live release is what `current` points at;  status.json is only the last receive's
    # receipt and goes stale after a rollback.
    live = RUNTIME / "current" / "release.json"
    status_file = live if live.exists() else RUNTIME / "status.json"
    if not status_file.exists():
        if host_kind() == "mac" and (MAC_RUNTIME / ".git").exists():
            return check_mac_runtime(
                report, runner, expected or read_tip(network, runner), updater, previous
            )
        why = f"no {status_file} (a Mac reads the published runtime instead)"
        report.add("runtime", "WARN", why, state="unknown", category="fleet-tool", reason=why)
        return {"state": "unknown", "status": "WARN", "reason": why, "head": None, "tip": None}
    return check_release_runtime(report, status_file, network, runner)


def check_release_runtime(
    report: Report, status_file: Path, network: bool, runner: Callable = subprocess.run
) -> dict:
    """A host still on Mac-pushed release copies (before 2026-10-19)."""
    afc = find_repo("AI-Fleet-Coordinator")
    status = json.loads(status_file.read_text())
    status.setdefault("status", "paused" if (RUNTIME / "paused").exists() else "ready")
    commit = str(status.get("source_commit", ""))
    if (RUNTIME / "paused").exists():
        report.add(
            "runtime:updates",
            "WARN",
            "paused (fleet-cli-release resume turns the Mac's pushes back on)",
            state="unknown",
            category="fleet-tool",
        )
    # A host with no checkout (the Hetzner server may have none) asks GitHub directly.
    if afc:
        main, source = remote_main_with_source(afc, network, runner)
    else:
        main, source = (remote_ls_remote(AFC_REMOTE_URL, runner), "remote") if network else ("", "")
    fields = {"category": "fleet-tool", "installed": commit or None, "expectedRev": main or None}
    rt = {"head": commit or None, "tip": main or None}

    def finish(status_word: str, detail: str, row_state: str) -> dict:
        report.add("runtime", status_word, detail, state=row_state, reason=detail, **fields)
        rt.update(state=row_state, status=status_word, reason=detail)
        return rt

    if not main:
        return finish(
            "WARN", f"release {commit[:7]} ({status.get('status')}); origin/main unknown", "unknown"
        )
    if commit == main:
        if source != "remote":
            return finish(
                "WARN",
                f"release built from the local origin/main ref {main[:7]};  GitHub was not read",
                "unknown",
            )
        return finish("OK", f"release built from origin/main {main[:7]}", "current")
    raw = (
        git_try(afc, "diff", "--name-only", commit, main, "--", *SHIPPED, runner=runner)
        if afc
        else None
    )
    if raw is None:
        # No checkout, or a commit not fetched here:  the doctor cannot tell, so it says so.
        return finish(
            "WARN",
            f"release built from {commit[:7]}, origin/main {main[:7]}:  cannot compare (no checkout, or a commit not fetched here)",
            "unknown",
        )
    changed = [line for line in raw.splitlines() if is_shipped(line)]
    if not changed:
        detail = f"release built from {commit[:7]};  no shipped file changed up to origin/main {main[:7]}"
        if source != "remote":
            return finish("WARN", detail + " (a local ref;  GitHub was not read)", "unknown")
        return finish("OK", detail, "current")
    return finish(
        "FAIL",
        f"release built from {commit[:7]};  {len(changed)} shipped files changed up to origin/main {main[:7]}:  the Mac's fleet-cli-sync has not pushed them",
        "stale",
    )


def check_checkouts(
    report: Report, network: bool, runner: Callable = subprocess.run, host: str | None = None
) -> dict:
    """Each CLI checkout against its GitHub main.  On the Mac these read ~/Code, the human tree,
    so they are tagged `human-tree` and Muster leaves them out of its verdict."""
    category = "human-tree" if (host or host_kind()) == "mac" else "fleet-tool"
    states = {}
    for name in REPOS:
        check = f"checkout:{name}"
        repo = find_repo(name)
        if not repo:
            why = "no checkout under " + ", ".join(str(root) for root in code_roots())
            report.add(check, "WARN", why, state="unknown", category=category, reason=why)
            states[name] = "unknown"
            continue
        head = git(repo, "rev-parse", "HEAD", runner=runner)
        branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD", runner=runner)
        main, source = remote_main_with_source(repo, network, runner)
        fields = {"category": category, "installed": head or None, "expectedRev": main or None}
        if branch != "main":
            row_state, status, detail = "stale", "WARN", f"on {branch}, not main"
        elif main and head != main:
            row_state, status, detail = (
                "stale",
                "FAIL",
                f"main at {head[:7]}, origin/main {main[:7]}:  run code-main-sync",
            )
        elif main and source == "remote":
            row_state, status, detail = "current", "OK", f"main {head[:7]}"
        else:
            row_state, status, detail = (
                "unknown",
                "WARN",
                f"main {head[:7]};  GitHub was not read, so only the local origin/main ref was compared",
            )
        report.add(check, status, detail, state=row_state, reason=detail, **fields)
        states[name] = row_state
    return states


def dir_is_root_safe(directory: str) -> bool:
    """Whether root may run binaries from `directory`:  owned by root and not group- or world-writable.

    A directory another user can write (``/home/jay/.local/bin``) can hold a binary that user
    planted, and the doctor runs what it finds (``probe_version`` runs ``<tool> --version``), so
    as root such a directory is never searched.  A missing directory is harmless and kept.
    """
    try:
        info = os.stat(directory)
    except OSError:
        return True
    return info.st_uid == 0 and not (info.st_mode & (stat.S_IWGRP | stat.S_IWOTH))


def tool_path_dirs(euid: int | None = None) -> list[str]:
    """The registry's search path:  TOOL_PATH_DIRS, then the caller's PATH.

    Run as root, a directory another user can write is left out (see ``dir_is_root_safe``), so
    the doctor never executes a binary as root from one.  The ``jay`` login's own tools are
    checked by running the doctor as ``jay``, where ``{home}/.local/bin`` is that directory.
    """
    as_root = (os.geteuid() if euid is None else euid) == 0
    dirs: list[str] = []
    for entry in [d.format(home=HOME) for d in TOOL_PATH_DIRS] + os.environ.get("PATH", "").split(
        os.pathsep
    ):
        if not entry or entry in dirs:
            continue
        if as_root and not dir_is_root_safe(entry):
            continue
        dirs.append(entry)
    return dirs


def command_path(name: str) -> str | None:
    found = shutil.which(name, path=os.pathsep.join(tool_path_dirs()))
    if found:
        return found
    for directory in COMMAND_FALLBACK_DIRS:
        candidate = directory / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return f"{candidate} (not on PATH)"
    return None


def check_commands(report: Report) -> None:
    """Presence only:  the `tool:<name>` rows carry each command's currency."""
    for name in COMMANDS:
        path = command_path(name)
        report.add(
            f"command:{name}",
            "OK" if path else "FAIL",
            path or "not on PATH",
            state="current" if path else "missing",
            category="presence",
            tool=name,
            reason="present (presence only;  currency is on tool:" + name + ")"
            if path
            else "not found",
        )


def check_catalogs(report: Report, host: str | None = None) -> None:
    host = host or host_kind()
    # The tree this host runs:  the Mac's published runtime, the fleet-cli release, else a checkout.  A release
    # checkout left on a Mac is the server's layout and never the Mac's source, so it is not judged here.
    base = runtime_base(host_layout(host)) or (RUNTIME / "current")
    repo = find_repo("AI-Fleet-Coordinator")
    human = bool(repo) and base == repo
    for rel, required in CATALOGS:
        present = (base / rel).exists()
        status = "OK" if present else ("FAIL" if required else "WARN")
        report.add(
            f"catalog:{Path(rel).name}",
            status,
            f"{'present' if present else 'missing'} in {base}",
            state="current" if present else "missing",
            category="human-tree" if human else "presence",
        )


def mac_link_runs(link: Path, script: str) -> str | None:
    """Which runtime this command runs:  "managed", "release", or None when it says nothing.

    A link into a runtime says so by its target.  A wrapper script says so by its text:  the
    server's wrappers exec current/<script>, and the Mac's own hook wrappers exec the managed
    runtime's script.
    """
    try:
        resolved = os.path.realpath(link)
    except OSError:
        return None
    if resolved == os.path.realpath(MAC_RUNTIME / "scripts" / script):
        return "managed"
    if resolved == os.path.realpath(RUNTIME / "current" / "scripts" / script):
        return "release"
    try:
        text = link.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if RELEASE_PATH_FRAGMENT in text and script in text:
        return "release"
    if MANAGED_PATH_FRAGMENT in text and script in text:
        return "managed"
    return None


def mac_runtime_layout() -> str:
    """ "managed" or "release":  the runtime layout this Mac runs.

    The Mac's own fleet tool commands are the evidence:  they are what this host runs.  A
    fleet-cli release checkout left on disk is the server's layout (retired on the Mac since
    2026-10-19), so it never decides the branch:  the Mac is judged by the runtime it actually
    uses, and the leftover earns a row of its own.
    """
    for command, script in MAC_SIMPLE_TOOLS:
        layout = mac_link_runs(HOME / ".local/bin" / command, script)
        if layout:
            return layout
    # No command says otherwise:  the managed runtime is the only runtime on this host when it is
    # there at all, so the Mac is mac-style and its own link rows report anything broken.  A managed
    # runtime published as a plain file copy has no .git, and its commands still point at it.
    if (MAC_RUNTIME / ".git").exists():
        return "managed"
    return "release"


def host_layout(host: str | None = None) -> str:
    """The runtime layout this host runs:  "managed" (the Mac's published runtime) or "release"."""
    host = host or host_kind()
    return mac_runtime_layout() if host == "mac" else "release"


def runtime_base(layout: str | None = None) -> Path | None:
    """The tree whose files this host runs:  the Mac's published runtime, else the fleet-cli
    release, else a checkout."""
    layout = layout or host_layout()
    order = (
        (MAC_RUNTIME, RUNTIME / "current")
        if layout == "managed"
        else (RUNTIME / "current", MAC_RUNTIME)
    )
    for base in order:
        if base.exists():
            return base
    return find_repo("AI-Fleet-Coordinator")


def check_tool_files(report: Report) -> None:
    base = runtime_base()
    for rel in TOOL_FILES:
        present = bool(base and (base / rel).is_file())
        report.add(
            f"tool-file:{rel}",
            "OK" if present else "FAIL",
            f"{'present' if present else 'missing'} in {base}",
            state="current" if present else "missing",
            category="presence",
        )


def check_fleet_mode_doc(report: Report, rt: dict | None = None) -> None:
    """The Mac keeps a copy of the doc at ~/apps/FLEET-MODE.md;  the repo copy is canonical."""
    if not MAC_FLEET_MODE_DOC.is_file():
        return  # the server has no ~/apps copy:  fleet-mode reads the release's docs/FLEET-MODE.md
    base = runtime_base()
    repo_doc = base / "docs/FLEET-MODE.md" if base else None
    rt_state = (rt or {}).get("state", "unknown")
    if not repo_doc or not repo_doc.is_file():
        report.add(
            "fleet-mode-doc",
            "WARN",
            f"no docs/FLEET-MODE.md in {base} to compare with {MAC_FLEET_MODE_DOC}",
            state="unknown",
            category="fleet-tool",
        )
    elif repo_doc.read_bytes() == MAC_FLEET_MODE_DOC.read_bytes():
        report.add(
            "fleet-mode-doc",
            "OK",
            f"{MAC_FLEET_MODE_DOC} equals the repo copy",
            # Equal to the runtime's copy is current only while the runtime is at the tip.
            state="current" if rt_state == "current" else "unknown",
            category="fleet-tool",
            reason=None if rt_state == "current" else "the runtime is not confirmed at the tip",
        )
    else:
        report.add(
            "fleet-mode-doc",
            "WARN",
            f"{MAC_FLEET_MODE_DOC} differs from {repo_doc}:  edit docs/FLEET-MODE.md in the repo and copy it to ~/apps",
            state="stale",
            category="fleet-tool",
        )


# The Zulip key prefix where it differs from the seat (simple_tools/zulip.py SEAT_FILE_OVERRIDES).
ZULIP_PREFIX_OVERRIDES = {"GROK": "GROK_BUILD"}
_names_cache: dict[str, frozenset[str] | None] = {}
_names_reason_cache: dict[str, str] = {}
_UNSET = object()

# The doctor's own scoped token per Infisical folder:  one token per folder, so the doctor
# proves a folder only with a grant that names that folder.  The account is the token's
# registry name in the host's approved store, which is the doctor's own token file on every
# host:  a headless run never reads the login keychain.
DOCTOR_TOKEN_ACCOUNTS = {
    ("fleet-ops", "/zulip"): "fleet-doctor-zulip-ro",
    ("fleet-ops", "/linear"): "fleet-doctor-linear-ro",
    ("ai-fleet-coordinator", "/fleetlink"): "fleet-doctor-fleetlink-ro",
    ("ai-fleet-coordinator", "/fleet-doctor-sentry"): "fleet-doctor-sentry-ro",
}


def shared_client():
    """The shared scoped Infisical client, imported from beside this script.

    The doctor runs as `python3 -I` on the server, which leaves this folder off sys.path,
    so the path is added here.  None when the client is not beside the doctor:  the doctor
    then reports the listing as unknown rather than failing the whole run."""
    scripts = Path(__file__).resolve().parent
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    try:
        import fleet_infisical
    except ImportError:
        return None
    return fleet_infisical


def infisical_names(
    folder: str, env: dict[str, str], project: str = "fleet-ops"
) -> frozenset[str] | None:
    """Key NAMES in one Infisical folder, through the doctor's own scoped token.

    No value reaches this process:  the shared client asks for names only.  The token is
    the doctor's own, read from its own store (the account below), and it is the only
    grant the read runs under:  the general ambient binding is a wider grant than this
    one, so it never stands in for it.
    None when the folder cannot be read.  Fleet-OPS unless `project` says otherwise.  Once
    per folder per run."""
    cache_key = folder if project == "fleet-ops" else f"{project}:{folder}"
    if cache_key in _names_cache:
        return _names_cache[cache_key]
    names: frozenset[str] | None = None
    reason = ""
    client = shared_client()
    if client is None:
        reason = "the shared Infisical client is not importable"
    else:
        scoped = dict(env)
        scoped[client.ENV_READ_PATHS] = folder
        account = DOCTOR_TOKEN_ACCOUNTS.get((project, folder), "")
        status = "no-token"
        read_token = ""
        if account:
            try:
                read_token, status = client.token_from_store(account, scoped, HOME)
            except client.SecretsError:
                # A store that refuses is a reported reason, never a failed run:  the
                # doctor reports which credential is missing and keeps going.
                read_token, status = "", "token-unreadable"
        if read_token:
            try:
                project_id = client.infisical_project_id(scoped, HOME, project)
                names = frozenset(
                    client.list_project_names(
                        project_id, folder, scoped, token=read_token, timeout=60
                    )
                )
            except TimeoutError:
                names = None
                reason = "the scoped read timed out"
            except (client.SecretsError, OSError, ValueError):
                names = None
                reason = "the scoped read was refused"
            finally:
                read_token = ""
        elif account:
            reason = "the %s service-token store is unavailable or refused (%s)" % (account, status)
        else:
            reason = "no scoped token is registered for %s %s" % (project, folder)
    _names_cache[cache_key] = names
    _names_reason_cache[cache_key] = reason
    return names


def infisical_names_reason(folder: str, project: str = "fleet-ops") -> str:
    """Why the last listing of that folder could not be read, or "" when it was read.

    The reason names the account whose store was refused,  so a report says which
    credential is missing instead of a generic warning.
    """
    cache_key = folder if project == "fleet-ops" else f"{project}:{folder}"
    return _names_reason_cache.get(cache_key, "")


def seat_has_fleetlink_token(
    seat: str,
    env: dict[str, str],
    fleetlink_names: frozenset[str] | None | object = _UNSET,
) -> bool | None:
    """Whether this seat holds a FleetLink token, from the environment or from Infisical.

    A seat without one cannot run the fleetlink server, so the doctor does not ask it to
    register one.  None is not the same as False:  it means the token names could not be
    listed, and the doctor reports that as unknown rather than dropping the check.
    Pass `fleetlink_names` when the caller already listed `/fleetlink` once for this run.
    """
    code = seat_file(seat)
    if env.get(f"FLEETLINK_TOKEN_{code}"):
        return True
    if fleetlink_names is _UNSET:
        names = infisical_names("/fleetlink", env, "ai-fleet-coordinator")
    else:
        names = fleetlink_names
    if names is None:
        return None
    return f"FLEETLINK_TOKEN_{code}" in names


def check_seat(
    report: Report,
    seat: str,
    env: dict[str, str],
    fleetlink: bool | None,
) -> None:
    code = seat_file(seat)
    zulip_names = infisical_names("/zulip", env)
    if zulip_names is None:
        reason = infisical_names_reason("/zulip", "fleet-ops")
        report.add(
            f"seat:{seat}",
            "WARN",
            "the doctor's own scoped token could not list the Infisical Fleet-OPS /zulip names"
            + (":  " + reason if reason else ""),
        )
        return
    prefix = ZULIP_PREFIX_OVERRIDES.get(code, code)
    zulip = all(f"{prefix}_ZULIP_{part}" in zulip_names for part in ("EMAIL", "KEY", "SITE"))
    linear_names = infisical_names("/linear", env) or frozenset()
    linear_env = bool(
        env.get(f"LINEAR_{code}_CLIENT_ID") and env.get(f"LINEAR_{code}_CLIENT_SECRET")
    )
    linear = (
        linear_env or {f"{code}_LINEAR_CLIENT_ID", f"{code}_LINEAR_CLIENT_SECRET"} <= linear_names
    )
    # An unreadable fleetlink listing must not hide a missing Zulip bot or Linear app.
    unreadable = fleetlink is None
    missing = [
        label
        for label, ok in (
            ("zulip bot", zulip),
            ("linear app", linear),
            ("fleetlink token", unreadable or bool(fleetlink)),
        )
        if not ok
    ]
    notes = ["missing " + ", ".join(missing)] if missing else []
    if unreadable:
        notes.append("the doctor's own scoped token could not list Infisical fleetlink token names")
    if missing:
        status = "FAIL"
    elif unreadable:
        status = "WARN"
    else:
        status = "OK"
    report.add(f"seat:{seat}", status, "; ".join(notes) or "all credentials present")


MCP_PROBE = b"".join(
    json.dumps(m).encode() + b"\n"
    for m in (
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "fleet-tools-doctor", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    )
)


class ClientConfigError(ValueError):
    """A named client source is invalid; its contents are never included."""


def client_servers(seat: str, home: Path = HOME) -> dict:
    source = "Claude client JSON" if seat == "CLAUDE" else "Codex client TOML"
    try:
        if seat == "CLAUDE":
            data = json.loads((home / ".claude.json").read_text())
            field = "mcpServers"
        elif seat == "CODEX":
            text = (home / ".codex/config.toml").read_text()
            try:
                import tomllib
            except ImportError:
                # Python < 3.11 (a Mac's /usr/bin/python3 is 3.9) has no TOML parser:  fall back to the
                # table headers for the server names.  Their env cannot be read, so none is forwarded.
                return {name: {} for name in codex_mcp_names(text)}
            data = tomllib.loads(text)
            field = "mcp_servers"
        else:
            return {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, ImportError):
        raise ClientConfigError(source + " unavailable or malformed") from None
    if not isinstance(data, dict) or not isinstance(data.get(field, {}), dict):
        raise ClientConfigError(source + " has invalid server registry")
    servers = data.get(field, {})
    for name, server in servers.items():
        if not isinstance(name, str) or not isinstance(server, dict):
            raise ClientConfigError(source + " has invalid server entry")
        env = server.get("env", {})
        if not isinstance(env, dict) or any(
            not isinstance(k, str) or not isinstance(v, str) for k, v in env.items()
        ):
            raise ClientConfigError(source + " has invalid server environment")
    return servers


# The stdio MCP server the seats register is the fleet's own local Simple-Tools server.  The name
# the fleet writes is "simple-chat":  fleet-cli-release.py writes that key into a host's Codex
# config and install_mcp.py installs the server under it.
MCP_STDIO_NAMES = ("simple-chat",)
MCP_CANONICAL_NAME = "simple-chat"


def registered_env(seat: str, home: Path = HOME) -> dict[str, str]:
    """Client files supply only nonsecret locale settings, never credentials or identity.

    Approved credentials come from the process environment or the consumer's own scoped
    token.  Client-file
    values cannot override either source or redirect credential lookup.
    """
    servers = client_servers(seat, home)
    server = next((servers[name] for name in MCP_STDIO_NAMES if name in servers), {})
    env = server.get("env", {})
    return {key: value for key, value in env.items() if key in {"LANG", "LC_ALL"}}


def check_mcp_startup(report: Report, seat: str, runner: Callable = subprocess.run) -> None:
    """Start the seat's stdio MCP the way a client does and ask for its tools.  A release that is
    missing a file the server reads fails here, before any agent notices (2026-10-16)."""
    if not shutil.which("simple-chat"):
        report.add(f"mcp-start:{seat}", "FAIL", "simple-chat is not on PATH")
        return
    try:
        result = runner(
            ["simple-chat", "mcp", "--default-seat=%s" % seat],
            input=MCP_PROBE,
            env={**registered_env(seat), **os.environ},
            capture_output=True,
            timeout=60,
            check=False,
        )
    except ClientConfigError as exc:
        report.add(f"mcp-start:{seat}", "FAIL", str(exc))
        return
    except subprocess.TimeoutExpired:
        report.add(f"mcp-start:{seat}", "FAIL", "simple-chat mcp did not answer within 60 seconds")
        return
    count = None
    for line in (result.stdout or b"").splitlines():
        try:
            reply = json.loads(line)
        except ValueError:
            continue
        if reply.get("id") == 2:
            count = len(((reply.get("result") or {}).get("tools")) or [])
    if count:
        report.add(f"mcp-start:{seat}", "OK", f"simple-chat mcp serves {count} tools")
    else:
        first = (result.stderr or b"").decode("utf-8", "replace").strip().splitlines()[:1]
        why = first[0][:160] if first else f"exit {result.returncode}"
        report.add(f"mcp-start:{seat}", "FAIL", f"simple-chat mcp did not list its tools:  {why}")


def codex_mcp_names(text: str) -> list[str]:
    """Server names in a Codex config.toml:  quoted keys, sub-tables and inline tables all count."""
    try:
        import tomllib
    except ImportError:  # Python < 3.11:  fall back to the table headers
        names: list[str] = []
        for line in text.splitlines():
            m = re.match(r'\s*\[mcp_servers\.(?:"([^"]+)"|([A-Za-z0-9_-]+))', line)
            if m and (m.group(1) or m.group(2)) not in names:
                names.append(m.group(1) or m.group(2))
        return names
    try:
        return list((tomllib.loads(text).get("mcp_servers") or {}).keys())
    except tomllib.TOMLDecodeError:
        return []


def check_mcp(report: Report, fleetlink_tokens: dict[str, bool | None]) -> None:
    """The registrations each seat holds:  the fleet's stdio server and FleetLink.

    A seat without a FleetLink token cannot run the fleetlink server, so it is not asked to
    register one.  The token reading is passed in, so this check never lists credentials
    itself and stays a pure function of the client files.  None means the token names could
    not be read, and the row says so instead of passing the seat.  The map must carry
    CODEX and CLAUDE:  a missing key is treated as unreadable, not as no token.
    """
    tokens = fleetlink_tokens
    for seat in ("CODEX", "CLAUDE"):
        label = "mcp:" + seat.lower()
        if seat not in tokens:
            report.add(label, "FAIL", "internal: fleetlink token map missing " + seat)
            continue
        try:
            names = sorted(client_servers(seat, HOME))
        except ClientConfigError as exc:
            report.add(label, "FAIL", str(exc))
            continue
        registered = [name for name in MCP_STDIO_NAMES if name in names]
        lacking = []
        unreadable = []
        if not registered:
            lacking.append(MCP_CANONICAL_NAME)
        if "fleetlink" not in names:
            token = tokens[seat]
            if token is None:
                unreadable.append("fleetlink")
            elif token:
                lacking.append("fleetlink")
        status = "OK"
        detail = "registered: " + (", ".join(names) or "none")
        if lacking:
            status = "WARN"
            detail += ";  missing " + ", ".join(lacking)
        if unreadable:
            status = "WARN"
            detail += ";  " + ", ".join(unreadable) + " token names could not be read"
        report.add(label, status, detail)


# --- AFC-1011:  one harmless real call per tool family, through each named seat's own route ----
# A registration NAME proves nothing (owner, Dec 16, 2026):  a connector can list tools and then
# fail on every call.  `--probe-families` (which needs --seats, and is off unless asked for, so the
# 15-minute LaunchAgent run is unchanged) starts each named seat's own server, asks for its tools,
# makes one harmless read call per tool family as that seat, and writes `probe:<seat>:<family>` for
# each call and `probe:<seat>:tools` for the list.
#
# One route per seat.  The seat's assigned hosted adapter is its bearer route, and the route to
# check:  when it is installed, all seven calls go through it in one process.  A seat with no adapter
# uses the fleet's stdio server, which serves every family but the Git relay (hosted only), so such
# a seat's `git` row is `dispatch` with no route.
#
# Each family row is exactly one of:
#   ok        the call answered.                                   OK,   state current
#   policy    a deliberate exclusion:  forbidden, a seat or relay policy that names the seat, a
#             paused seat, an identity outside the connection.    OK,   state absent
#   config    a credential or installation gap on the route the seat uses:  a refused or missing
#             credential or bearer.  Red:  the gap Muster must show.   FAIL, state stale
#   dispatch  the route is broken:  an unknown tool, another protocol error, an upstream failure, a
#             timeout, a server that will not start, or no route at all.   FAIL, state missing
# `policy` is only ever one of the codes in POLICY_CODES;  every other refusal is `config`, and
# anything the doctor cannot place is `dispatch`, never a pass.
# A row also carries `probe` (the word above), `seat`, `family`, `route`, `code` and `toolsListed`;
# Muster reads only the fields every row has, so these need no change there.
#
# The doctor reads no credential itself.  Each server reads its own seat's, as it does for that
# seat's client:  the adapter the seat's own bearer file, the stdio server the seat's own bearer and
# bot key.  No tool result is written down:  only the state, a closed code, the seat a whoami
# named, and at most one cleaned line of a server's own stderr.

ROUTE_STDIO = "stdio"
ROUTE_HOSTED = "hosted"
ROUTE_ORDER = (ROUTE_STDIO, ROUTE_HOSTED)
ROUTE_LABELS = {ROUTE_STDIO: "simple-chat mcp", ROUTE_HOSTED: "the assigned hosted adapter"}
ADAPTER_DIR = Path(
    ".local/libexec"
)  # under HOME:  one <seat>-simple-tools (stdio_launcher/install.py)

PROBE_REPO = "Simple-With-Us/AI-Fleet-Coordinator"
PROBE_PR = 3111  # a merged pull request of this repo;  the call only reads it
# (family, tool, arguments):  one harmless read per tool family.  Every call also names the seat in
# `identity`, and all seven travel the one route the seat has.
FAMILY_PROBES = (
    ("zulip", "whoami", {}),
    ("linear", "linear_whoami", {}),
    ("notes", "notes_list", {"limit": 1}),
    ("recall", "recall_stats", {}),
    ("fleetlink", "fleetlink_whoami", {}),
    ("eavesdropper", "eavesdropper_status", {}),
    ("git", "gr_wf_pr_get", {"repo": PROBE_REPO, "number": PROBE_PR}),
)
# What the stdio server does not serve:  the gr_* tools are hosted only.
HOSTED_ONLY = frozenset({"gr_wf_pr_get"})
PROBE_FIRST_ID = 100  # tools/list keeps the startup probe's own id 2
FAMILY_HOSTED_TIMEOUT = 150  # one process:  the handshake, tools/list and seven live calls
FAMILY_STDIO_TIMEOUT = 150  # a seat with no adapter:  the handshake, tools/list and six live calls
FAMILY_WORKERS = 4  # seats are probed at the same time;  rows still come out in seat order
PROBE_ENROLLMENT_KNOB = "FLEET_TOOLS_DOCTOR_PROBE_SEATS"
PROBE_ENROLLMENT_TOKEN = "FLEET_KNOBS_INFISICAL_TOKEN"
PROBE_ENROLLMENT_FOLDER = "/fleet-tools-doctor"
SCHEDULED_PROBE_BUDGET = 360  # Leave four minutes of the 600-second unit for other doctor checks.
PROBE_SNAPSHOT_RELATIVE = ".local/state/fleet-tools/scheduled-probes.json"
PROBE_SNAPSHOT_MAX_BYTES = 512 * 1024
PROBE_SNAPSHOT_MAX_AGE = 2 * 60 * 60  # The hourly timer can run late or miss one run.
PROBE_RESULT_NAME = re.compile(r"probe:[A-Z][A-Z0-9-]{0,39}:([a-z]+)")
PROBE_SNAPSHOT_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}(?:/[a-z][a-z0-9_]{0,39})?")

PROBE_OK = "ok"
PROBE_POLICY = "policy"
PROBE_CONFIG = "config"
PROBE_DISPATCH = "dispatch"
# The probe word in the vocabulary every row already has.
PROBE_ROW_STATE = {
    PROBE_OK: ("OK", "current"),
    PROBE_POLICY: ("OK", "absent"),
    PROBE_CONFIG: ("FAIL", "stale"),
    PROBE_DISPATCH: ("FAIL", "missing"),
}
PROBE_CATEGORY = "fleet-tool"
# A deliberate exclusion:  the seat is not meant to have this family, so the row is information.
POLICY_CODES = frozenset(
    {
        "forbidden",
        "seat_policy",
        "seat_not_in_policy",
        "paused",
        "identity_not_allowed",
        "fleetlink_seat_disabled",
    }
)
# A credential or installation gap on the route the seat uses (mcp/tools.py, the hosted Worker's
# ToolError codes, gr-refusal.js for the relay's own reasons, and the adapter launcher's causes):
# red, because it is the gap Muster must show.
CONFIG_CODES = frozenset(
    {
        "not_authorized",
        "not_configured",
        "bearer_refused",
        "bearer_rejected",
        "no_app_credential",
        "bearer_missing",
        "bearer_custody",
        "bearer_format",
        "bearer_mismatch",
        "fleetlink_refused",
        "fleetlink_expired",
    }
)
# The assigned adapter's launcher answers every request with this error and names its cause
# (scripts/simple_tools/stdio_launcher/launcher.py);  its other causes are a broken installation.
LAUNCHER_REFUSAL = -32001
ADAPTER_CAUSES = {
    "bearer_missing": "no bearer file for this seat, so the assigned hosted adapter serves nothing",
    "bearer_custody": "the seat's bearer file failed the assigned hosted adapter's custody check",
    "bearer_format": "the seat's bearer file is not this seat's bearer, so the adapter serves nothing",
}
# simple-chat exits 3 when it refuses the seat's identity, credential or bearer:  a gap on the route.
# Any other exit before it serves is no route.
REFUSED_EXIT = 3
TOOL_ERROR_META = "simple-tools/error"  # mcp/tools.py ERROR_META_KEY
GUARD_PHRASE = "bearer check failed"  # the stdio server's own bearer guard writes plain text
PROBE_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,59}")
PROBE_SEAT_RE = re.compile(r"[A-Z][A-Z0-9-]{0,39}")
# A seat tag and nothing else:  letters, digits, a hyphen or an underscore, so a name can never
# carry a path separator or a dot into the adapter's path.
SEAT_NAME_RE = re.compile(r"[A-Z][A-Z0-9_-]{0,39}")
NAMED_CODE_RE = re.compile(r"\(([a-z][a-z0-9_]{0,59})\)")
TOKEN_SHAPED_RE = re.compile(r"\b(?:sbt|gbb)_[A-Za-z0-9_-]{8,}")
LONG_RUN_RE = re.compile(r"[A-Za-z0-9_+/=-]{32,}")
UNSAFE_CHAR_RE = re.compile(r"[^A-Za-z0-9 _.,:;()/'@<>\[\]\\-]+")
# What names the doctor's own session's seat.  The seat a probe acts as comes from --seats alone
# (the adapter's own bearer, or --default-seat), so none of these is passed on:  an AGENT_SEAT left
# in the doctor's shell would otherwise outrank --default-seat and start that seat's server instead
# (simple_tools/identity.py), and the bearer gate refuses a bearer that disagrees with it
# (simple_tools/fleet_bearer.py).
SEAT_HINTS = ("AGENT_LAUNCH_SEAT", "AGENT_LAUNCHER", "AGENT_SEAT", "AGENT_TAG")


def _probe_line(message: dict) -> bytes:
    return json.dumps(message).encode() + b"\n"


def family_probe_input(seat: str, calls) -> bytes:
    """The startup probe's own handshake and tools/list (MCP_PROBE, unchanged), then one tools/call
    per (index, probe) in `calls`, each naming the seat in `identity`."""
    lines = [MCP_PROBE]
    for index, (_, tool, arguments) in calls:
        lines.append(
            _probe_line(
                {
                    "jsonrpc": "2.0",
                    "id": PROBE_FIRST_ID + index,
                    "method": "tools/call",
                    "params": {"name": tool, "arguments": {**arguments, "identity": seat}},
                }
            )
        )
    return b"".join(lines)


def probe_env(base: dict) -> dict:
    """The probe's environment with none of the doctor's own seat hints in it."""
    return {name: value for name, value in base.items() if name not in SEAT_HINTS}


def probe_replies(stdout) -> dict:
    """id -> the first reply carrying that id.  A line that is not JSON, or not a reply, is skipped,
    so a line cut short by a timeout costs nothing but itself."""
    if isinstance(stdout, str):
        stdout = stdout.encode("utf-8", "replace")
    replies: dict = {}
    for line in (stdout or b"").splitlines():
        try:
            reply = json.loads(line)
        except (ValueError, RecursionError):
            continue
        for item in reply if isinstance(reply, list) else [reply]:
            if isinstance(item, dict) and "id" in item and ("result" in item or "error" in item):
                replies.setdefault(item["id"], item)
    return replies


def safe_line(text: str, limit: int = 160) -> str:
    """One line of a server's own message, made safe for a row:  no bearer or token-shaped run, no
    control or exotic characters, and no more than `limit` characters."""
    text = TOKEN_SHAPED_RE.sub("[omitted]", text)
    text = LONG_RUN_RE.sub("[omitted]", text)
    text = UNSAFE_CHAR_RE.sub("?", text)
    return " ".join(text.split())[:limit]


def first_line(raw) -> str:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    lines = (raw or "").strip().splitlines()
    return safe_line(lines[0]) if lines else ""


def _unstarted(code: str, why: str, timeout: int) -> dict:
    """A route that was refused before any server was started (`code` and `why` say why)."""
    return {
        "replies": {},
        "exit": None,
        "problem": None,
        "code": code,
        "why": why,
        "stderr": "",
        "timeout": timeout,
    }


def run_probe_server(argv, payload, env, timeout, runner: Callable = subprocess.run) -> dict:
    """Start one of the seat's servers with `payload` on stdin and collect what it answered.

    `replies` holds the answers that came before the server ended, `exit` its exit code, `stderr`
    the first line of its stderr, and `problem` why it did not finish:  "timeout", the exception's
    name, or None.  What it answered before a timeout is kept, so only the calls left without a
    reply read as broken."""
    result = _unstarted("", "", timeout)
    result.update(code=None, why=None)
    try:
        done = runner(
            argv, input=payload, env=env, capture_output=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as exc:
        result.update(
            replies=probe_replies(exc.stdout), problem="timeout", stderr=first_line(exc.stderr)
        )
        return result
    except OSError as exc:  # the server is not there, or will not execute
        result.update(problem=exc.__class__.__name__)
        return result
    result.update(
        replies=probe_replies(done.stdout), exit=done.returncode, stderr=first_line(done.stderr)
    )
    return result


def adapter_path(seat: str) -> Path:
    return HOME / ADAPTER_DIR / f"{seat.lower()}-simple-tools"


def no_hosted_route(seat: str, *, assigned_only: bool = False) -> dict | None:
    """Why `seat` has no assigned hosted adapter on this host, as a route that was never started, or
    None when it has one.  The seat name becomes a path here, so it is a seat tag or nothing:  a
    name with a slash or a dot in it must never point the doctor at a file to run."""
    if not SEAT_NAME_RE.fullmatch(seat):
        return _unstarted(
            "not_a_seat",
            f"{safe_line(seat, 40)} is not a seat name, so no adapter is looked for",
            FAMILY_HOSTED_TIMEOUT,
        )
    adapter = adapter_path(seat)
    info = os.lstat(adapter) if os.path.lexists(adapter) else None
    # A regular file, never a symlink:  the installer writes one, and the launcher holds its own
    # transport to the same rule.
    if info is None or not stat.S_ISREG(info.st_mode) or not os.access(adapter, os.X_OK):
        shown = "~/" + str(ADAPTER_DIR / adapter.name)
        return _unstarted(
            "no_route",
            f"no assigned hosted adapter at {shown} on this host",
            FAMILY_HOSTED_TIMEOUT,
        )
    if assigned_only and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
        return _unstarted(
            "adapter_custody",
            "the scheduled adapter must be owned by this user and cannot be writable by others",
            FAMILY_HOSTED_TIMEOUT,
        )
    return None


def start_hosted_route(
    seat: str, calls, runner: Callable = subprocess.run, *, timeout: int = FAMILY_HOSTED_TIMEOUT
) -> dict:
    """Start the seat's assigned hosted adapter, with no arguments, as its client starts it."""
    return run_probe_server(
        [str(adapter_path(seat))],
        family_probe_input(seat, calls),
        probe_env(os.environ),
        timeout,
        runner,
    )


def start_stdio_route(seat: str, calls, runner: Callable = subprocess.run) -> dict:
    """Start the fleet's stdio server for a seat that has no adapter, as check_mcp_startup starts it."""
    try:
        # What check_mcp_startup gives the server.  HOME is passed on purpose:  as a default
        # argument it is bound when the module loads, and a reader that points HOME elsewhere
        # (a test) would otherwise have the real one read.
        env = {**registered_env(seat, HOME), **os.environ}
    except ClientConfigError as exc:
        return _unstarted("client_config", str(exc), FAMILY_STDIO_TIMEOUT)
    if not shutil.which("simple-chat"):
        return _unstarted("not_on_path", "simple-chat is not on PATH", FAMILY_STDIO_TIMEOUT)
    return run_probe_server(
        ["simple-chat", "mcp", f"--default-seat={seat}"],
        family_probe_input(seat, calls),
        probe_env(env),
        FAMILY_STDIO_TIMEOUT,
        runner,
    )


def _closed(value) -> str | None:
    return value if isinstance(value, str) and PROBE_CODE_RE.fullmatch(value) else None


def refusal_state(code: str | None, reason: str | None) -> str | None:
    """The probe word for a tool error's code, or for a relay refusal's reason:  `policy` for a
    deliberate exclusion, `config` for a credential or installation gap, None for neither."""
    for value in (code, reason):
        if value in POLICY_CODES:
            return PROBE_POLICY
        if value in CONFIG_CODES:
            return PROBE_CONFIG
    return None


def classify_reply(reply: dict) -> tuple[str, str, str]:
    """(state, code, why) of one answer.  Only a result that is not a tool error is `ok`;  an error is
    `policy` when its code or reason is a deliberate exclusion, `config` when it is a credential or
    installation gap, and `dispatch` otherwise."""
    if "error" in reply:
        error = reply["error"] if isinstance(reply["error"], dict) else {}
        code, message = error.get("code"), error.get("message")
        data = error.get("data") if isinstance(error.get("data"), dict) else {}
        cause = _closed(data.get("cause"))
        if code == LAUNCHER_REFUSAL and cause in ADAPTER_CAUSES:
            return PROBE_CONFIG, cause, ADAPTER_CAUSES[cause]
        if isinstance(message, str) and message.startswith("Unknown tool"):
            return PROBE_DISPATCH, "unknown_tool", ""
        why = f"a protocol error {code}"
        return (
            PROBE_DISPATCH,
            "protocol_error",
            why + (f":  {safe_line(message)}" if message else ""),
        )
    result = reply.get("result")
    if not isinstance(result, dict):
        return PROBE_DISPATCH, "protocol_error", "the reply carried no result"
    if result.get("isError") is not True:
        return PROBE_OK, None, "answered"
    code, reason = tool_error(result)
    shown = f"relay_refused/{reason}" if code == "relay_refused" and reason else code or reason
    state = refusal_state(code, reason)
    if state is not None:
        return state, shown, ""
    if code is None:
        return classify_guard_text(result)
    return PROBE_DISPATCH, shown, ""


def tool_error(result: dict) -> tuple[str | None, str | None]:
    """(code, reason) of a tool error:  the fleet's servers write both in `_meta` and as JSON in the
    text.  (None, None) when neither is there (the stdio server's own bearer guard writes plain text)."""
    meta = result.get("_meta")
    error = meta.get(TOOL_ERROR_META) if isinstance(meta, dict) else None
    if not isinstance(error, dict):
        error = {}
        for item in result.get("content") or []:
            text = item.get("text") if isinstance(item, dict) else None
            if isinstance(text, str):
                try:
                    found = json.loads(text)
                except ValueError:
                    continue
                if isinstance(found, dict):
                    error = found
                    break
    return _closed(error.get("code")), _closed(error.get("reason"))


def classify_guard_text(result: dict) -> tuple[str, str, str]:
    """The stdio server's own guard, which answers a call in plain text when the seat's bearer no
    longer passes the gateway (simple_tools/mcp/stdio.py, call_guard)."""
    for item in result.get("content") or []:
        text = item.get("text") if isinstance(item, dict) else ""
        if isinstance(text, str) and GUARD_PHRASE in text:
            named = NAMED_CODE_RE.search(text)
            # "<seat>'s own bearer was not accepted (not_authorized)"
            state = refusal_state(named.group(1) if named else None, None)
            if state is not None:
                return state, named.group(1), ""
            if "did not match" in text:  # the gateway named another seat for this bearer
                return (
                    PROBE_CONFIG,
                    "bearer_mismatch",
                    "the gateway named another seat for this bearer",
                )
            return (
                PROBE_DISPATCH,
                "bearer_check",
                "the seat's bearer did not pass the gateway guard"
                + (f" ({named.group(1)})" if named else ""),
            )
    return PROBE_DISPATCH, "tool_error", "a tool error with no code"


def unanswered(result: dict) -> tuple[str, str, str]:
    """(state, code, why) for a request that got no reply:  why the server stopped serving."""
    if result["why"]:  # refused before anything was started
        return PROBE_DISPATCH, result["code"], result["why"]
    if result["problem"] == "timeout":
        return PROBE_DISPATCH, "timeout", f"no reply before the {result['timeout']}-second timeout"
    if result["problem"] is not None:
        return (
            PROBE_DISPATCH,
            "not_started",
            f"the server could not be started ({result['problem']})",
        )
    code, line = result["exit"], result["stderr"]
    tail = f":  {line}" if line else ""
    if code == REFUSED_EXIT and not result["replies"]:
        # A startup refusal:  the server would not serve this seat's identity, credential or bearer.
        named = NAMED_CODE_RE.search(line)
        return (
            PROBE_CONFIG,
            named.group(1) if named else f"exit_{code}",
            f"the server exited {code} before serving{tail}",
        )
    if code == 0:
        return (
            PROBE_DISPATCH,
            "no_reply",
            "the server closed its output without answering" + tail,
        )
    return PROBE_DISPATCH, "no_reply", f"the server exited {code}{tail}"


def listed_tools(result: dict) -> int | None:
    """How many tools the route's tools/list answered, or None when it did not answer."""
    reply = result["replies"].get(2)  # the startup probe's own tools/list id
    answer = reply.get("result") if isinstance(reply, dict) else None
    tools = answer.get("tools") if isinstance(answer, dict) else None
    return len(tools) if isinstance(tools, list) else None


def answered_seat(reply: dict) -> str | None:
    """The seat a whoami answer names, when it names one (its structuredContent)."""
    result = reply.get("result")
    structured = result.get("structuredContent") if isinstance(result, dict) else None
    if isinstance(structured, dict):
        for key in ("authenticated_seat", "seat"):
            value = structured.get(key)
            if isinstance(value, str) and PROBE_SEAT_RE.fullmatch(value):
                return value
    return None


# The worst state first:  a broken route, then a gap, then an exclusion, then a pass.
PROBE_WORST_FIRST = (PROBE_DISPATCH, PROBE_CONFIG, PROBE_POLICY, PROBE_OK)


def tools_probe_row(seat: str, routes: dict, listed: dict) -> dict:
    """The per-seat row that records whether the route's tools/list returned zero tools.  A route that
    advertises none is red:  an events-only seat lists zero, and a client with a cached list then
    fails every call."""
    clauses, states = [], []
    for route in ROUTE_ORDER:
        if route not in routes:  # the route this seat does not use is not asked
            continue
        label = ROUTE_LABELS[route]
        if listed[route] is None:
            # Unanswered:  by a reply that was an error (an unavailable transport), or because the
            # server never got to it.
            reply = routes[route]["replies"].get(2)
            state, code, _ = (
                classify_reply(reply) if reply is not None else unanswered(routes[route])
            )
            clauses.append(f"{label}: not answered ({code})")
        elif listed[route] == 0:
            state = PROBE_DISPATCH
            clauses.append(f"{label}: zero tools, so a client with a cached list fails every call")
        else:
            state = PROBE_OK
            clauses.append(f"{label}: {listed[route]} tools")
        states.append(state)
    state = next(word for word in PROBE_WORST_FIRST if word in states)
    return {
        "check": f"probe:{seat}:tools",
        "seat": seat,
        "state": state,
        "code": None,
        "why": "tools/list " + ";  ".join(clauses),
        "tool": None,
        "family": None,
        "route": None,
        "tools_listed": None,
        "fields": {"stdioTools": listed.get(ROUTE_STDIO), "hostedTools": listed.get(ROUTE_HOSTED)},
    }


def probe_seat(
    seat: str,
    runner: Callable = subprocess.run,
    *,
    assigned_only: bool = False,
    timeout: int = FAMILY_HOSTED_TIMEOUT,
) -> list[dict]:
    """Probe one seat through its own route:  all seven families through its assigned hosted adapter
    when it has one, and otherwise six through the stdio server and none for the Git relay.  Returns
    the seat's rows' data:  `tools` first, then one per family in FAMILY_PROBES order."""
    calls = list(enumerate(FAMILY_PROBES))
    no_adapter = no_hosted_route(seat, assigned_only=assigned_only)
    hosted = assigned_only or no_adapter is None
    if hosted:
        result = (
            no_adapter
            if no_adapter is not None
            else start_hosted_route(seat, calls, runner, timeout=timeout)
        )
        routes = {ROUTE_HOSTED: result}
    else:
        stdio = [(index, probe) for index, probe in calls if probe[1] not in HOSTED_ONLY]
        routes = {ROUTE_STDIO: start_stdio_route(seat, stdio, runner)}
    listed = {route: listed_tools(result) for route, result in routes.items()}
    rows = [tools_probe_row(seat, routes, listed)]
    for index, (family, tool, _) in enumerate(FAMILY_PROBES):
        if hosted:
            route = ROUTE_HOSTED
        elif tool in HOSTED_ONLY:
            route = None  # the Git relay is hosted only, and this seat has no adapter
        else:
            route = ROUTE_STDIO
        if route is None:
            state, code, why = unanswered(no_adapter)
            count = None
        else:
            reply = routes[route]["replies"].get(PROBE_FIRST_ID + index)
            state, code, why = (
                classify_reply(reply) if reply is not None else unanswered(routes[route])
            )
            count = listed[route]
        if state == PROBE_OK:
            # An ok row needs no code;  a whoami answer names the seat the route acted as.
            code, why = None, "answered"
            if tool == "whoami":
                named = answered_seat(reply)
                if named is not None and named != seat:
                    state, code, why = (
                        PROBE_DISPATCH,
                        "seat_mismatch",
                        f"answered as {named}, not {seat}",
                    )
                elif named is not None:
                    why = f"answered as {named}"
        if count == 0:
            zero = f"tools/list returned zero tools on {ROUTE_LABELS[route]}"
            why = f"{why};  {zero}" if why else zero
        rows.append(
            {
                "check": f"probe:{seat}:{family}",
                "seat": seat,
                "state": state,
                "code": code,
                "why": why,
                "tool": tool,
                "family": family,
                "route": route,
                "tools_listed": count,
                "fields": {},
            }
        )
    return rows


def crashed_probe_rows(seat: str, exc: BaseException) -> list[dict]:
    """Every row a seat would have, each red:  a probe that cannot run is never read as a pass, and
    one seat's accident never ends the doctor."""
    why = f"the probe could not run ({type(exc).__name__})"
    rows = [
        {
            "check": f"probe:{seat}:tools",
            "seat": seat,
            "state": PROBE_DISPATCH,
            "code": "probe_error",
            "why": why,
            "tool": None,
            "family": None,
            "route": None,
            "tools_listed": None,
            "fields": {"stdioTools": None, "hostedTools": None},
        }
    ]
    for family, tool, _ in FAMILY_PROBES:
        rows.append(
            {
                "check": f"probe:{seat}:{family}",
                "seat": seat,
                "state": PROBE_DISPATCH,
                "code": "probe_error",
                "why": why,
                "tool": tool,
                "family": family,
                "route": None,
                "tools_listed": None,
                "fields": {},
            }
        )
    return rows


def add_probe_row(report: Report, row: dict) -> None:
    state = row["state"]
    status, row_state = PROBE_ROW_STATE[state]
    detail = f"{state}: {row['code']}" if row["code"] else f"{state}: {row['why']}"
    if row["code"] and row["why"]:
        detail += f";  {row['why']}"
    fields = {
        "probe": state,
        "seat": row["seat"],
        "code": row["code"],
        "family": row["family"],
        "route": row["route"],
        "toolsListed": row["tools_listed"],
    }
    fields.update(row["fields"])
    report.add(
        row["check"],
        status,
        detail,
        state=row_state,
        category=PROBE_CATEGORY,
        tool=row["tool"],
        reason=detail,
        **fields,
    )


def check_families(
    report: Report,
    seats,
    runner: Callable = subprocess.run,
    workers: int = FAMILY_WORKERS,
    *,
    assigned_only: bool = False,
    timeout: int = FAMILY_HOSTED_TIMEOUT,
) -> None:
    """`probe:<seat>:tools` and `probe:<seat>:<family>` for each named seat, in seat order however
    the probes finish.  A seat named twice is probed once:  a row's label is its identity."""
    seats = list(dict.fromkeys(str(seat).strip().upper() for seat in seats))
    seats = [seat for seat in seats if seat]
    if not seats:
        return

    def one(seat: str) -> list[dict]:
        try:
            return probe_seat(seat, runner, assigned_only=assigned_only, timeout=timeout)
        except Exception as exc:  # one seat's accident must not end the doctor
            return crashed_probe_rows(seat, exc)

    if workers > 1 and len(seats) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(seats))) as pool:
            results = list(pool.map(one, seats))
    else:
        results = [one(seat) for seat in seats]
    for seat_rows in results:
        for row in seat_rows:
            add_probe_row(report, row)


def read_probe_enrollment(report: Report) -> tuple[str, ...]:
    """Resolve scheduled enrollment before other checks can inherit the reader binding."""
    check = "probe:enrollment"
    if not os.environ.get(PROBE_ENROLLMENT_TOKEN):
        os.environ.pop(PROBE_ENROLLMENT_TOKEN, None)
        report.add(
            check,
            "OK",
            "Scheduled probes are not configured",
            state="absent",
            category=PROBE_CATEGORY,
            code="reader_unbound",
        )
        return ()
    scripts = str(Path(__file__).resolve().parent)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)  # The hourly unit runs Python in isolated mode.
    try:
        from fleet_knobs import source, values
        from fleet_knobs.registry import Spec

        try:
            enrollment = source.fetch_named(
                (PROBE_ENROLLMENT_KNOB,), project_id=source.PROJECT_ID, path=PROBE_ENROLLMENT_FOLDER
            )
        except source.FetchFailed:
            report.add(
                check,
                "FAIL",
                f"{PROBE_ENROLLMENT_KNOB} could not be read from Infisical",
                state="stale",
                category=PROBE_CATEGORY,
                code="enrollment_unavailable",
            )
            return ()
    except ImportError:
        report.add(
            check,
            "FAIL",
            "The fleet knobs client is unavailable",
            state="missing",
            category=PROBE_CATEGORY,
            code="reader_missing",
        )
        return ()
    finally:
        # This token belongs to the enrollment reader, even when the read fails.
        os.environ.pop(PROBE_ENROLLMENT_TOKEN, None)

    try:
        spec = Spec(PROBE_ENROLLMENT_KNOB, "list", "AFC-1000")
        seats = values.parse(spec, enrollment.get(PROBE_ENROLLMENT_KNOB, ""))
        if any(not PROBE_SEAT_RE.fullmatch(seat) for seat in seats):
            raise ValueError("invalid seat tag")
    except ValueError:
        report.add(
            check,
            "FAIL",
            f"{PROBE_ENROLLMENT_KNOB} requires seat tags",
            state="stale",
            category=PROBE_CATEGORY,
            code="enrollment_invalid",
        )
        return ()
    if seats:
        return seats
    report.add(
        check,
        "OK",
        "No seats enrolled for scheduled probes",
        state="absent",
        category=PROBE_CATEGORY,
        code="no_enrollment",
    )
    return ()


def scheduled_probe_timeout(seat_count: int) -> int:
    """Share the unit's probe budget across the estimated waves of adapter processes."""
    waves = (seat_count + FAMILY_WORKERS - 1) // FAMILY_WORKERS
    return min(FAMILY_HOSTED_TIMEOUT, SCHEDULED_PROBE_BUDGET // max(1, waves))


def keep_scheduled_probe_snapshot(report: Report) -> None:
    """Persist only check identifiers and closed outcomes, with the time they were observed."""
    rows = []
    for row in report.rows:
        if not row["check"].startswith("probe:"):
            continue
        code = safe_line(row.get("code") or "", limit=80)
        rows.append(
            [
                row["check"],
                row["status"],
                row["state"],
                code if PROBE_SNAPSHOT_CODE.fullmatch(code) else "",
            ]
        )
    snapshot = {"schemaVersion": 1, "generatedAt": utc_now(), "rows": rows}
    try:
        if len(json.dumps(snapshot, indent=2).encode("utf-8")) >= PROBE_SNAPSHOT_MAX_BYTES:
            raise ValueError("scheduled probe report is too large")
        write_report(HOME / PROBE_SNAPSHOT_RELATIVE, snapshot)
    except (OSError, ValueError):
        report.add(
            "probe:snapshot",
            "FAIL",
            "Could not save the scheduled probe report",
            state="missing",
            category=PROBE_CATEGORY,
        )


def scheduled_probe_rows(snapshot: dict) -> list | None:
    rows = snapshot.get("rows")
    if snapshot.get("schemaVersion") != 1 or not isinstance(rows, list) or not rows:
        return None
    if len(rows) > 4001:  # At most eight rows per enrolled seat, plus enrollment.
        return None
    permitted_states = set(PROBE_ROW_STATE.values())
    families = {probe[0] for probe in FAMILY_PROBES} | {"tools"}
    seen = set()
    for row in rows:
        if not isinstance(row, list) or len(row) != 4 or any(not isinstance(x, str) for x in row):
            return None
        name, status, state, code = row
        match = PROBE_RESULT_NAME.fullmatch(name)
        if (
            name in seen
            or (name != "probe:enrollment" and (match is None or match[1] not in families))
            or (status, state) not in permitted_states
            or (
                code
                and (not PROBE_SNAPSHOT_CODE.fullmatch(code) or code != safe_line(code, limit=80))
            )
        ):
            return None
        seen.add(name)
    return rows


def read_scheduled_probe_snapshot(report: Report, now: Callable = time.time) -> None:
    """Expose the hourly outcome to the existing read-only Muster route without making calls."""
    path = HOME / PROBE_SNAPSHOT_RELATIVE
    snapshot = read_private_metadata(path, os.geteuid(), PROBE_SNAPSHOT_MAX_BYTES)
    if snapshot is None:
        unreadable = os.path.lexists(path)
        report.add(
            "probe:snapshot",
            "WARN" if unreadable else "OK",
            "Scheduled probe report is unreadable" if unreadable else "No scheduled probe report",
            state="unknown" if unreadable else "absent",
            category=PROBE_CATEGORY,
        )
        return
    generated = parse_utc(snapshot.get("generatedAt"))
    rows = scheduled_probe_rows(snapshot)
    age = now() - generated if generated is not None else -1
    if rows is None or age < 0:
        report.add(
            "probe:snapshot",
            "WARN",
            "Scheduled probe report is invalid",
            state="unknown",
            category=PROBE_CATEGORY,
        )
        return
    if age > PROBE_SNAPSHOT_MAX_AGE:
        report.add(
            "probe:snapshot",
            "WARN",
            "Scheduled probe report is older than two hours",
            state="stale",
            category=PROBE_CATEGORY,
        )
        return
    report.add(
        "probe:snapshot",
        "OK",
        "Scheduled probe report is current",
        state="current",
        category=PROBE_CATEGORY,
        observedAt=snapshot["generatedAt"],
    )
    for name, status, state, code in rows:
        detail = f"Scheduled probe {state}" + (f" ({code})" if code else "")
        report.add(name, status, detail, state=state, category=PROBE_CATEGORY, code=code or None)


# --- AFC-461:  fleet tool currency ------------------------------------------------------------


def git_blob(data: bytes) -> str:
    """The git blob id of these bytes (what `git hash-object --no-filters` prints)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def tree_blobs(repo: Path, rev: str, pathspecs, runner: Callable = subprocess.run) -> dict | None:
    """{repo path: blob id} at `rev` for these pathspecs, or None when git cannot answer."""
    out = git_try(repo, "ls-tree", "-r", "-z", rev, "--", *pathspecs, runner=runner)
    if out is None:
        return None
    blobs = {}
    for entry in out.split("\0"):
        meta, _, path = entry.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and parts[1] == "blob" and path:
            blobs[path] = parts[2]
    return blobs


def file_history(repo: Path, rev: str, path: str, runner: Callable = subprocess.run) -> list | None:
    """[(commit, blob after it)] newest first for one path on `rev`'s history, or None."""
    out = git_try(
        repo,
        "log",
        "--format=%x00%H",
        "--raw",
        "--no-abbrev",
        "--no-renames",
        "-n",
        "300",
        rev,
        "--",
        path,
        runner=runner,
    )
    if out is None:
        return None
    history = []
    for chunk in out.split("\0"):
        lines = chunk.strip().splitlines()
        if not lines:
            continue
        blob = None
        for line in lines[1:]:
            if line.startswith(":"):
                fields = line.split("\t")[0].split()
                if len(fields) >= 4:
                    blob = fields[3]
        if blob:
            history.append((lines[0].strip(), blob))
    return history


def copy_reference(
    repo: Path, rt: dict, runner: Callable = subprocess.run
) -> tuple[str | None, str]:
    """(revision, what it is) that installed copies are compared with:  the tip of main when it was
    read and is in the object store, else the runtime's HEAD (then only a difference is conclusive)."""
    tip, head = rt.get("tip"), rt.get("head")
    if tip and git_has_commit(repo, tip, runner):
        return tip, "tip"
    return (head, "head") if head else (None, "none")


def compare_copy(
    name: str, spec: dict, repo: Path, rt: dict, runner: Callable = subprocess.run, extra_pairs=()
) -> dict:
    """Compare one installed copy with main, file by file.  Returns the row's fields."""
    root = HOME / spec["root"]
    entry = root / spec["entry"]
    tool_fields = {"category": "fleet-tool", "tool": name, "expectedRev": rt.get("tip")}
    if not entry.is_file():
        why = f"{entry} is not installed"
        return dict(
            tool_fields, status="FAIL", state="missing", detail=f"{why}:  {spec['fix']}", reason=why
        )
    ref, kind = copy_reference(repo, rt, runner)
    pathspecs = [repo_path for _, repo_path in spec["files"]] + [d for _, d, _ in spec["trees"]]
    pathspecs += [repo_path for _, repo_path in extra_pairs]
    blobs = tree_blobs(repo, ref, pathspecs, runner) if ref else None
    if blobs is None:
        why = "git could not list main's files to compare with"
        return dict(tool_fields, status="WARN", state="unknown", detail=why, reason=why)
    pairs = list(spec["files"]) + list(extra_pairs)
    for inst_dir, repo_dir, recursive in spec["trees"]:
        for repo_path in sorted(blobs):
            if not repo_path.startswith(repo_dir + "/"):
                continue
            rel = repo_path[len(repo_dir) + 1 :]
            parts = rel.split("/")
            if recursive:
                if any(p in ("tests", "__pycache__") for p in parts) or rel.endswith(".pyc"):
                    continue
            elif len(parts) != 1 or not rel.endswith(".py"):
                continue
            pairs.append((f"{inst_dir}/{rel}", repo_path))
    expected_installed = {inst for inst, _ in pairs}
    extra = []
    for inst_dir, _, recursive in spec["trees"]:
        base = root / inst_dir
        if not base.is_dir():
            continue
        if recursive:
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = [d for d in dirnames if d not in ("tests", "__pycache__")]
                for fname in filenames:
                    if fname.endswith(".pyc") or fname == "tests":
                        continue
                    rel = os.path.relpath(os.path.join(dirpath, fname), root)
                    if rel not in expected_installed:
                        extra.append(rel)
        else:
            for child in sorted(base.iterdir()):
                rel = f"{inst_dir}/{child.name}"
                if child.is_file() and child.name.endswith(".py") and rel not in expected_installed:
                    extra.append(rel)
    differ, absent = [], []
    for inst_rel, repo_path in pairs:
        path = Path(inst_rel) if os.path.isabs(inst_rel) else root / inst_rel
        if repo_path not in blobs:
            continue  # a pair whose source is not on main is not this tool's business
        if not path.is_file():
            absent.append(repo_path)
            continue
        try:
            blob = git_blob(path.read_bytes())
        except OSError:
            absent.append(repo_path)
            continue
        if blob != blobs[repo_path]:
            differ.append((repo_path, blob))
    if not (differ or absent or extra):
        if kind == "tip":
            detail = f"every copied file equals main {short(ref)}"
            return dict(
                tool_fields,
                status="OK",
                state="current",
                installed=short(ref),
                detail=detail,
                reason=detail,
            )
        why = f"the copies equal the runtime HEAD {short(ref)}, but the tip of main " + (
            f"{short(rt.get('tip'))} is not in the object store"
            if rt.get("tip")
            else "was not read"
        )
        return dict(
            tool_fields,
            status="WARN",
            state="unknown",
            installed=short(ref),
            detail=why,
            reason=why,
        )
    later: set = set()
    local_edit, oldest_match, oldest_index = [], None, -1
    for repo_path, blob in differ:
        history = file_history(repo, ref, repo_path, runner) or []
        index = next((i for i, (_, b) in enumerate(history) if b == blob), None)
        if index is None:
            local_edit.append(repo_path)
            continue
        later.update(commit for commit, _ in history[:index])
        if index > oldest_index:
            oldest_index, oldest_match = index, history[index][0]
    parts = []
    if differ:
        parts.append(f"{len(differ)} differ ({_names(p for p, _ in differ)})")
    if absent:
        parts.append(f"{len(absent)} not installed ({_names(absent)})")
    if extra:
        parts.append(f"{len(extra)} extra ({_names(extra)})")
    if local_edit:
        installed, behind = "local edit", None
        parts.append(
            f"no commit on main ever held {_names(local_edit)} as installed (a local edit, or a copy from an unmerged branch)"
        )
    else:
        installed = short(oldest_match) if oldest_match else None
        behind = len(later) if differ else None
    against = f"main {short(ref)}" if kind == "tip" else f"the runtime HEAD {short(ref)}"
    count = "" if behind is None else f";  {behind} later commits"
    why = f"files from {against}:  " + ", ".join(parts)
    return dict(
        tool_fields,
        status="FAIL",
        state="stale",
        installed=installed,
        behindCommits=behind,
        detail=f"{root} differs from {against}{count}:  {', '.join(parts)}:  {spec['fix']}",
        reason=why,
    )


def _names(items, limit: int = 4) -> str:
    names = [Path(str(i)).name for i in items]
    return ", ".join(names[:limit]) + (
        f" and {len(names) - limit} more" if len(names) > limit else ""
    )


def add_tool_row(report: Report, name: str, fields: dict) -> None:
    fields = dict(fields)
    report.add(f"tool:{name}", fields.pop("status"), fields.pop("detail"), **fields)


def inherit_row(name: str, rt: dict, how: str) -> dict:
    status = rt.get("status") or STATUS_FOR_STATE.get(rt.get("state", "unknown"), "WARN")
    detail = f"{how};  runtime {rt.get('state')}"
    return dict(
        runtime_fields(rt, how), status=status, detail=detail, category="fleet-tool", tool=name
    )


def check_lane_tools(report: Report, rt: dict, runner: Callable = subprocess.run) -> None:
    """The Mac's ~/apps/lane-tools, through `install_tools plan tools` run from the runtime."""
    scripts = MAC_RUNTIME / "scripts"
    stable = HOME / "apps/lane-tools"
    base = {"category": "fleet-tool", "tool": "lane", "expectedRev": rt.get("tip")}
    if not (scripts / "fleet_lanes/install_tools.py").is_file():
        why = f"no fleet_lanes/install_tools.py in {scripts}"
        add_tool_row(
            report, "lane", dict(base, status="WARN", state="unknown", detail=why, reason=why)
        )
        return
    try:
        out = runner(
            [
                sys.executable,
                "-I",
                "-c",
                RUNPY,
                str(scripts),
                "fleet_lanes.install_tools",
                "plan",
                "tools",
            ],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=60,
            check=False,
            stdin=subprocess.DEVNULL,
        )
        text, code = out.stdout or "", out.returncode
    except (OSError, subprocess.SubprocessError) as exc:
        text, code = "", f"({type(exc).__name__})"
    header = re.search(r"^== tools\s+stable dir (.+?)\s+\[([a-z]+)\]\s*$", text, re.MULTILINE)
    version = ""
    try:
        version = re.search(
            r"^sha=([0-9a-f]{7,40})$", (stable / "VERSION").read_text(), re.MULTILINE
        ).group(1)
    except (OSError, AttributeError):
        version = ""
    base["installed"] = version[:7] or None
    if code != 0 or not header:
        why = f"install_tools plan answered with text the doctor does not recognise (exit {code})"
        add_tool_row(
            report, "lane", dict(base, status="WARN", state="unknown", detail=why, reason=why)
        )
        return
    plan_state = header.group(2)
    section = text[header.end() :].split("\n== ", 1)[0]
    listed = section.split("already identical", 1)[0]
    changed = re.findall(r"^ {3}(\S+) +(\S.*?)\s*$", listed, re.MULTILINE)
    changed = [(word, rel) for word, rel in changed if not word[0].isdigit()]
    deletes = "WILL DELETE" in section
    shim_changed = re.search(r"^ {3}shim \S+/lane \[(?!same\])", section, re.MULTILINE) is not None
    only_version = (
        plan_state == "stale"
        and [rel for _, rel in changed] == ["VERSION"]
        and not deletes
        and not shim_changed
    )
    if plan_state == "missing":
        why = f"{stable} is not installed"
        add_tool_row(
            report,
            "lane",
            dict(
                base,
                status="FAIL",
                state="missing",
                detail=f"{why}:  python3 -m fleet_lanes.install_tools apply tools",
                reason=why,
            ),
        )
    elif plan_state == "current" or only_version:
        how = (
            f"{stable} equals the runtime's files"
            if plan_state == "current"
            else f"{stable} has every file of the runtime;  only VERSION still records {version[:7]}"
        )
        fields = inherit_row("lane", rt, how)
        fields["installed"] = version[:7] or None
        add_tool_row(report, "lane", fields)
    elif plan_state == "stale":
        names = [rel for _, rel in changed]
        behind = (
            commits_between(MAC_RUNTIME, version, rt["tip"], runner)
            if version and rt.get("tip")
            else None
        )
        count = "" if behind is None else f", {behind} commits behind main"
        why = (
            f"{stable} at {version[:7] or '?'}{count}:  {len(names)} files differ ({_names(names)})"
        )
        add_tool_row(
            report,
            "lane",
            dict(
                base,
                status="FAIL",
                state="stale",
                behindCommits=behind,
                detail=f"{why}:  python3 -m fleet_lanes.install_tools apply tools",
                reason=why,
            ),
        )
    else:
        why = f"install_tools plan says [{plan_state}], which the doctor does not treat as current"
        add_tool_row(
            report, "lane", dict(base, status="WARN", state="unknown", detail=why, reason=why)
        )


PLACEMENT_WATCH_STATUS = HOME / ".local/state/fleet/placement-watch-status.json"
PLACEMENT_WATCH_MAX_AGE_S = 3 * 3600


def check_placement_watch(
    report: Report, *, status_path: Path | None = None, now: float | None = None
) -> None:
    """A watcher that has gone quiet, cannot file, saw only part of the machine, or is held in dry run.  No row until it is installed:
    its first run writes the file."""
    path = PLACEMENT_WATCH_STATUS if status_path is None else status_path
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        age = (time.time() if now is None else now) - path.stat().st_mtime
    except FileNotFoundError:
        return
    except (OSError, ValueError) as exc:
        why = f"status file unreadable ({type(exc).__name__})"
        report.add(
            "placement-watch", "WARN", why, state="unknown", category="fleet-tool", reason=why
        )
        return
    if age > PLACEMENT_WATCH_MAX_AGE_S:
        why = f"last ran {int(age / 3600)} hours ago"
        report.add("placement-watch", "FAIL", why, state="stale", category="fleet-tool", reason=why)
    elif data.get("errors") or (
        not data.get("ok") and data.get("coverage") != "external-unreadable"
    ):
        why = "; ".join(str(e) for e in data.get("errors", ()))[:200] or "its inputs were stale"
        report.add(
            "placement-watch", "FAIL", why, state="failing", category="fleet-tool", reason=why
        )
    elif data.get("coverage") == "external-unreadable":
        held = "held in dry run, " if data.get("held") else ""
        why = (
            f"{held}could not read an external root, so {data.get('findings', 0)} findings is partial, "
            "not clean;  nothing on that root was forgotten"
        )
        report.add(
            "placement-watch", "WARN", why, state="unknown", category="fleet-tool", reason=why
        )
    elif data.get("held"):
        last = f", last acting run {data['last_acting_run']}" if data.get("last_acting_run") else ""
        why = (
            f"held in dry run, nothing filed:  {data.get('findings', 0)} findings, "
            f"{data.get('new', 0)} new{last}"
        )
        report.add(
            "placement-watch", "WARN", why, state="unknown", category="fleet-tool", reason=why
        )
    else:
        detail = f"{data.get('findings', 0)} findings, {data.get('new', 0)} new"
        report.add(
            "placement-watch", "OK", detail, state="current", category="fleet-tool", reason=detail
        )


def check_mac_tools(report: Report, rt: dict, runner: Callable = subprocess.run) -> None:
    """Mac:  where each fleet tool runs from, and whether that is the tip of main."""
    for command, script in MAC_SIMPLE_TOOLS:
        link = HOME / ".local/bin" / command
        target = MAC_RUNTIME / "scripts" / script
        if not link.exists():
            why = f"{link} is not installed"
            add_tool_row(
                report,
                command,
                dict(
                    status="FAIL",
                    state="missing",
                    detail=why,
                    reason=why,
                    category="fleet-tool",
                    tool=command,
                ),
            )
        elif mac_link_runs(link, script) == "managed":
            # The Mac's own hook wrapper (AFC-564:  ~/.local/libexec/simple-tools-hooks/platform-letter) sets the
            # registry settings every hook needs and then runs the runtime's script, so it runs the runtime too.
            if os.path.realpath(link) == os.path.realpath(target):
                why = f"{link} links into the runtime"
            else:
                why = f"{link} runs the managed runtime through the host's hook wrapper"
            add_tool_row(report, command, inherit_row(command, rt, why))
        else:
            why = f"{link} resolves to {os.path.realpath(link)}, not the managed runtime"
            add_tool_row(
                report,
                command,
                dict(
                    status="FAIL",
                    state="stale",
                    detail=why,
                    reason=why,
                    category="fleet-tool",
                    tool=command,
                ),
            )
    # The `board` wrapper is retired (2026-10-28):  `simple-board` is the entry point and is already
    # checked through FLEET_TOOLS and MAC_SIMPLE_TOOLS, so no `board` row is emitted.  A row for a
    # deliberately retired wrapper would be a permanent false failure in the published report.
    # The installed copies are not checked here:  check_mac_copies judges them on every Mac,
    # whichever runtime layout this one has.
    check_lane_tools(report, rt, runner)
    share = command_path("fleetlink")
    why = "presence only:  FleetLink has no managed runtime on the Mac, so currency is not checked"
    add_tool_row(
        report,
        "fleetlink",
        dict(
            status="WARN" if share else "FAIL",
            state="unknown" if share else "missing",
            detail=f"{share};  {why}" if share else "fleetlink is not on PATH",
            reason=why if share else "not found",
            category="fleet-tool",
            tool="fleetlink",
        ),
    )


def mac_copy_revision(runner: Callable = subprocess.run, tip: str | None = None) -> dict:
    """The revision the Mac's installed copies are judged against.

    `tip` is the tip of refs/heads/main as it was read from GitHub in this run,  and None when it
    was not read.  `head` is the managed runtime's own HEAD,  because that is the checkout the
    copies are compared against:  the layout's runtime dict names a different checkout (the
    fleet-cli release) on a Mac judged server-style,  and a foreign revision either judges the
    copies against the wrong commit or leaves the row a permanent WARN/unknown.

    A local origin/main ref is never a tip (the policy at the top of this file):  when the tip was
    not read,  or the runtime does not hold it,  copy_reference falls back to the runtime HEAD and
    the row answers WARN/unknown,  never current.
    """
    head = git_try(MAC_RUNTIME, "rev-parse", "HEAD", runner=runner)
    return {"tip": tip or None, "head": head or None}


def check_mac_copies(
    report: Report, runner: Callable = subprocess.run, tip: str | None = None
) -> None:
    """The Mac's installed copies (the fleet-rag install, fleet-mode) against the tip of main.

    These rows are about a copy on disk, not about where the Mac's commands run, so they hold for
    every Mac, whichever runtime layout this one has.  They rode check_mac_tools until AFC-1052:
    that function only runs when the Mac is judged mac-style, and a Mac that also carries a
    fleet-cli release checkout (the Mac publishes the server's bundle from it) was judged
    server-style, so every one of these rows was lost.  A stale ~/apps/fleet-rag then went
    unnoticed for days, and `recall contribute` failed with identity_required for every seat on
    the Mac.  The revision comes from the managed runtime itself (mac_copy_revision),  never from
    the layout's runtime dict.
    """
    rt = mac_copy_revision(runner, tip)
    for name in ("recall", "fleet-mode"):
        add_tool_row(report, name, compare_copy(name, COPY_SETS[name], MAC_RUNTIME, rt, runner))


def check_server_tools(
    report: Report, rt: dict, checkouts: dict, runner: Callable = subprocess.run
) -> None:
    """Server:  each wrapper execs current/<script>, and fleetlink runs from a FleetLink
    checkout on main."""
    for name, script in SERVER_WRAPPERS.items():
        path = HOME / ".local/bin" / name
        try:
            text = path.read_text(errors="replace")[:65536]
        except OSError:
            text = None
        common = {"category": "fleet-tool", "tool": name}
        if text is None:
            why = f"no wrapper at {path}"
            add_tool_row(
                report, name, dict(common, status="FAIL", state="missing", detail=why, reason=why)
            )
        elif ".local/share/fleet-cli/current" in text and script in text:
            add_tool_row(report, name, inherit_row(name, rt, f"{path} runs current/{script}"))
        else:
            why = f"{path} does not run current/{script}"
            add_tool_row(
                report, name, dict(common, status="FAIL", state="missing", detail=why, reason=why)
            )
    share = HOME / ".local/bin/fleetlink"
    common = {"category": "fleet-tool", "tool": "fleetlink"}
    fleetlink = checkouts.get("FleetLink", "unknown")
    if not share.exists():
        why = f"{share} is not installed"
        add_tool_row(
            report,
            "fleetlink",
            dict(common, status="FAIL", state="missing", detail=why, reason=why),
        )
    else:
        how = f"{share} runs the FleetLink checkout, which is {fleetlink} (see checkout:FleetLink)"
        status = {"current": "OK", "stale": "FAIL", "missing": "FAIL"}.get(fleetlink, "WARN")
        add_tool_row(
            report,
            "fleetlink",
            dict(common, status=status, state=fleetlink, detail=how, reason=how),
        )


# --- AFC-461:  the tool registry ----------------------------------------------------------------


def parse_version(text) -> dict | None:
    """The first version-looking token in the first lines of `text`:  {"text", "numbers", "pre"}."""
    if not text:
        return None
    for line in str(text).splitlines()[:5]:
        match = VERSION_RE.search(line)
        if match:
            pre = (match.group(2) or "").lower()
            return {
                "text": match.group(1) + (f"-{pre}" if pre else ""),
                "numbers": tuple(int(p) for p in match.group(1).split(".")),
                "pre": pre,
            }
    return None


def compare_versions(a: dict, b: dict) -> int:
    """-1, 0 or 1.  Numbers first;  then a pre-release (alpha, beta, rc, ...) sorts before its release.
    Other suffixes (build hashes, vendor tags) are ignored."""
    width = max(len(a["numbers"]), len(b["numbers"]))
    x = a["numbers"] + (0,) * (width - len(a["numbers"]))
    y = b["numbers"] + (0,) * (width - len(b["numbers"]))
    if x != y:
        return -1 if x < y else 1
    if a["pre"] and not b["pre"]:
        return -1
    if b["pre"] and not a["pre"]:
        return 1
    return 0


def tool_env() -> dict:
    env = dict(os.environ)
    env.update(
        PATH=os.pathsep.join(tool_path_dirs()),
        NO_COLOR="1",
        NO_UPDATE_NOTIFIER="1",
        npm_config_update_notifier="false",
        HOMEBREW_NO_AUTO_UPDATE="1",
        HOMEBREW_NO_ANALYTICS="1",
        HOMEBREW_NO_ENV_HINTS="1",
        GIT_TERMINAL_PROMPT="0",
    )
    return env


def probe_version(entry: dict, path: str, runner: Callable = subprocess.run) -> dict:
    """{"version": parsed or None, "raw": first line, "error": why the probe failed, or None}."""
    if entry.get("version_file"):
        try:
            raw = (HOME / entry["version_file"]).read_text(errors="replace")[:256]
        except OSError as exc:
            return {
                "version": None,
                "raw": None,
                "error": f"cannot read ~/{entry['version_file']} ({type(exc).__name__})",
            }
        return {"version": parse_version(raw), "raw": raw.strip()[:80], "error": None}
    try:
        out = runner(
            [path, *entry.get("version_args", ("--version",))],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=PROBE_TIMEOUT,
            check=False,
            stdin=subprocess.DEVNULL,
            env=tool_env(),
        )
    except subprocess.TimeoutExpired:
        return {
            "version": None,
            "raw": None,
            "error": f"--version did not answer within {PROBE_TIMEOUT} seconds",
            "timedOut": True,
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "version": None,
            "raw": None,
            "error": f"--version could not run ({type(exc).__name__})",
        }
    text = ((out.stdout or "") + "\n" + (out.stderr or "")).strip()
    version = parse_version(text)
    raw = text.splitlines()[0][:80] if text else ""
    if version is None and out.returncode != 0:
        return {"version": None, "raw": raw, "error": f"--version exited {out.returncode}"}
    return {"version": version, "raw": raw, "error": None}


def latest_source(entry: dict, real: str | None) -> tuple[str | None, str | None]:
    """Where this install's latest version is read:  ("brew", formula), ("npm", package),
    ("github", owner/repo) or (None, None)."""
    match = CELLAR_RE.search(real or "")
    if match:
        return "brew", match.group(1)
    if entry.get("npm"):
        return "npm", entry["npm"]
    if entry.get("github"):
        return "github", entry["github"]
    return None, None


def http_get(url: str, timeout: float = GITHUB_TIMEOUT) -> bytes:
    """GET a GitHub API URL without credentials (the doctor never sends a token)."""
    if not url.startswith("https://api.github.com/"):
        raise ValueError("only api.github.com is read")
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "fleet-tools-doctor"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(256 * 1024)


def npm_latest(package: str, runner: Callable = subprocess.run) -> dict:
    npm = shutil.which("npm", path=os.pathsep.join(tool_path_dirs()))
    if not npm:
        return {"version": None, "error": "npm is not installed"}
    try:
        out = runner(
            [npm, "view", package, "version"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=LATEST_TIMEOUT,
            check=False,
            stdin=subprocess.DEVNULL,
            env=tool_env(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "version": None,
            "error": f"npm view failed ({type(exc).__name__})",
            "timedOut": isinstance(exc, subprocess.TimeoutExpired),
        }
    version = parse_version(out.stdout) if out.returncode == 0 else None
    return {"version": version, "error": None if version else f"npm view exited {out.returncode}"}


def brew_latest(formulae, runner: Callable = subprocess.run) -> dict:
    """{formula: {"version", "error"}} from one `brew info --json=v2` (Homebrew's own metadata)."""
    names = sorted(set(formulae))
    brew = shutil.which("brew", path=os.pathsep.join(tool_path_dirs()))
    if not names:
        return {}
    if not brew:
        return {n: {"version": None, "error": "brew is not installed"} for n in names}
    try:
        out = runner(
            [brew, "info", "--json=v2", "--formula", *names],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=LATEST_TIMEOUT * 3,
            check=False,
            stdin=subprocess.DEVNULL,
            env=tool_env(),
        )
        data = json.loads(out.stdout) if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {
            n: {"version": None, "error": f"brew info failed ({type(exc).__name__})"} for n in names
        }
    found = {}
    for formula in (data or {}).get("formulae") or []:
        if isinstance(formula, dict):
            stable = ((formula.get("versions") or {}).get("stable")) or ""
            found[formula.get("name")] = parse_version(stable)
    return {
        n: {"version": found.get(n), "error": None if found.get(n) else "brew info did not list it"}
        for n in names
    }


def github_latest(repo: str, fetch: Callable = http_get) -> dict:
    try:
        data = json.loads(fetch(f"https://api.github.com/repos/{repo}/releases/latest"))
    except Exception as exc:  # noqa: BLE001 - any failure is "not read", never a crash
        return {"version": None, "error": f"GitHub releases not read ({type(exc).__name__})"}
    version = (
        parse_version(str((data or {}).get("tag_name") or "")) if isinstance(data, dict) else None
    )
    return {"version": version, "error": None if version else "GitHub release tag not recognised"}


def registry_row(
    entry: dict, host: str, path: str | None, probe: dict | None, latest: dict | None
) -> dict:
    """One registry tool's row fields.  `latest` is None when the tool has no latest source, else
    {"source", "version" (parsed or None), "error"}."""
    name = entry["name"]
    required = entry.get(host) == REQUIRED
    note = f"  ({entry['note']})" if entry.get("note") else ""
    row = {
        "category": entry["kind"],
        "tool": name,
        "required": required,
        "path": path,
        "version": None,
        "latest": None,
        "latestSource": (latest or {}).get("source"),
        "basis": None,
        "installed": None,
        "expectedRev": None,
        "behindCommits": None,
    }
    if not path:
        if required:
            why = f"not installed;  required on the {host}"
            return dict(row, status="FAIL", state="missing", detail=why + note, reason=why)
        why = "not installed (optional here)"
        return dict(row, status="OK", state="absent", detail=why + note, reason=why)
    probe = probe or {}
    if probe.get("error"):
        why = f"version probe failed:  {probe['error']}"
        return dict(row, status="WARN", state="unknown", detail=f"{path};  {why}{note}", reason=why)
    version = probe.get("version")
    if version is None:
        why = f"version output not recognised ({probe.get('raw') or 'empty'!r})"
        return dict(row, status="WARN", state="unknown", detail=f"{path};  {why}{note}", reason=why)
    row.update(version=version["text"], installed=version["text"])
    where = f"{version['text']} at {path}"
    if latest is None:
        why = "no latest source, so presence and host skew only"
        return dict(
            row,
            status="OK",
            state="current",
            basis="presence",
            detail=f"{where};  {why}{note}",
            reason=why,
        )
    source = latest["source"]
    if latest.get("version") is None:
        why = f"latest from {source} not read:  {latest.get('error')}"
        return dict(
            row, status="WARN", state="unknown", detail=f"{where};  {why}{note}", reason=why
        )
    row["latest"] = latest["version"]["text"]
    order = compare_versions(version, latest["version"])
    if order >= 0:
        why = f"{'at' if order == 0 else 'ahead of'} {source}'s latest {row['latest']}"
        return dict(
            row,
            status="OK",
            state="current",
            basis="latest",
            detail=f"{where};  {why}{note}",
            reason=why,
        )
    gap = f"behind {source}'s latest {row['latest']}"
    if VENDOR_CURRENCY_POLICY == "skew":
        return dict(
            row,
            status="OK",
            state="current",
            basis="skew",
            detail=f"{where};  {gap} (policy:  skew only){note}",
            reason=gap,
        )
    return dict(
        row,
        status="WARN",
        state="stale",
        basis="latest",
        detail=f"{where};  {gap}{note}",
        reason=gap,
    )


def safe_result(job, fallback):
    """One item's answer;  an unexpected error in it becomes `fallback`, never the whole batch's."""
    try:
        return job.result()
    except Exception as exc:  # noqa: BLE001 - isolate each item
        if isinstance(fallback, dict) and "error" in fallback:
            return dict(fallback, error=f"{fallback['error']} ({type(exc).__name__})")
        return fallback


def check_registry(
    report: Report,
    host: str,
    network: bool,
    runner: Callable = subprocess.run,
    fetch: Callable = http_get,
) -> None:
    """Every TOOL_REGISTRY row for this host:  installed, its version, and the latest one."""
    entries = [entry for entry in TOOL_REGISTRY if entry.get(host)]
    search = os.pathsep.join(tool_path_dirs())
    paths = {e["name"]: shutil.which(e["name"], path=search) for e in entries}
    reals = {n: (os.path.realpath(p) if p else None) for n, p in paths.items()}
    sources = {}
    for entry in entries:
        if paths[entry["name"]]:
            kind, ident = latest_source(entry, reals[entry["name"]])
            if kind:
                sources[entry["name"]] = (kind, ident)
    latest: dict = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=REGISTRY_WORKERS) as pool:
        probes = {
            e["name"]: pool.submit(probe_version, e, paths[e["name"]], runner)
            for e in entries
            if paths[e["name"]]
        }
        lookups = {}
        if network:
            brew = [ident for kind, ident in sources.values() if kind == "brew"]
            brew_job = pool.submit(brew_latest, brew, runner) if brew else None
            for name, (kind, ident) in sources.items():
                if kind == "npm":
                    lookups[name] = pool.submit(npm_latest, ident, runner)
                elif kind == "github":
                    lookups[name] = pool.submit(github_latest, ident, fetch)
            brew_found = safe_result(brew_job, {}) if brew_job else {}
            for name, (kind, ident) in sources.items():
                if kind == "brew":
                    latest[name] = dict(
                        brew_found.get(ident) or {"version": None, "error": "brew info failed"},
                        source="brew",
                    )
        for name, job in lookups.items():
            failed = {"version": None, "error": "latest lookup failed"}
            latest[name] = dict(safe_result(job, failed), source=sources[name][0])
        for name, (kind, _) in sources.items():
            latest.setdefault(
                name, {"source": kind, "version": None, "error": "not read (--no-network)"}
            )
        failed_probe = {"version": None, "raw": None, "error": "version probe failed"}
        results = {name: safe_result(job, failed_probe) for name, job in probes.items()}
    # One more try, alone, for whatever timed out while it shared the machine with the others.
    by_name = {e["name"]: e for e in entries}
    for name, result in results.items():
        if result.get("timedOut"):
            results[name] = probe_version(by_name[name], paths[name], runner)
    for name, found in latest.items():
        if found.get("timedOut") and sources.get(name, (None,))[0] == "npm":
            latest[name] = dict(npm_latest(sources[name][1], runner), source="npm")
    for entry in entries:
        name = entry["name"]
        fields = registry_row(entry, host, paths[name], results.get(name), latest.get(name))
        add_tool_row(report, name, fields)


def apply_skew(docs: list) -> None:
    """Mac/server skew:  a registry tool older than the same tool on the other host is stale.  Only
    when both hosts were reached, and never for an entry with "skew": False."""
    by_host = {d.get("host"): d for d in docs if isinstance(d, dict) and d.get("reachable")}
    if not ("mac" in by_host and "server" in by_host):
        return
    skewable = {e["name"] for e in TOOL_REGISTRY if e.get("skew", True)}

    def rows(doc):
        return {
            r.get("tool"): r
            for r in doc.get("checks") or []
            if isinstance(r, dict)
            and r.get("category") in ("platform-cli", "dev-tool")
            and r.get("tool") in skewable
            and r.get("version")
        }

    mac, server = rows(by_host["mac"]), rows(by_host["server"])
    for name in sorted(set(mac) & set(server)):
        a, b = parse_version(mac[name]["version"]), parse_version(server[name]["version"])
        if not (a and b):
            continue
        order = compare_versions(a, b)
        if order == 0:
            continue
        older, other, newer = (
            (mac[name], "server", server[name]) if order < 0 else (server[name], "mac", mac[name])
        )
        older["skew"] = {"host": other, "version": newer["version"]}
        if older.get("state") == "current":
            why = f"older than the {other} ({older['version']} < {newer['version']})"
            older.update(state="stale", status="WARN", basis="skew", reason=why)
            older["detail"] = f"{older.get('detail')};  {why}"


# --- AFC-486:  the Apple Notes service (the Operator's queue, the Mac runner, the action log) --------

NOTES_RUNNER_LABEL = "com.jay.operator-notes-runner"
NOTES_RUNNER_STATE = HOME / ".local/state/operator/notes-runner.json"
NOTES_ACTION_LOG = HOME / "Library/Logs/fleet/apple-notes-actions.jsonl"
NOTES_POLL_STALE_S = (
    180  # the runner long-polls every 25 s, so three minutes of silence means it is not polling
)
NOTES_QUEUE_STALE_S = 600  # a request waiting ten minutes means the runner is not taking work
NOTES_LOG_STALE_S = 1800  # unsent log lines older than this mean the runner stopped sending them
NOTES_LOG_ROTATIONS = (
    5  # apple-notes-coding.sh keeps .1 to .5 (simple_tools.notes.ACTION_LOG_ROTATIONS)
)


def _whole_lines(path: Path, size: int) -> int:
    """The bytes of `path` up to the end of its last whole line:  a torn tail (a write that failed part way) is never
    sent, so it is never counted as waiting to be."""
    try:
        with open(path, "rb") as fh:
            end = size
            while end > 0:  # back a window at a time, so a torn tail of any length is left out
                start = max(0, end - 64 * 1024)
                fh.seek(start)
                newline = fh.read(end - start).rfind(b"\n")
                if newline >= 0:
                    return start + newline + 1
                end = start
            return 0
    except OSError:
        return size


def _notes_unsent(cursor: dict) -> tuple[int, float | None]:
    """Bytes of the action log the runner has not read yet, and when the file that holds the first of them was last
    written:  the rest of the file its cursor names (by inode:  the current log or a rotated copy), then every newer
    file whole;  every kept file when it names none of them, or when that file is now shorter than the cursor (cut
    short), since the runner then sends them all again.  Only whole lines count."""
    files: list[tuple[int, int, float]] = []  # (inode, bytes of whole lines, mtime), oldest first
    for n in range(NOTES_LOG_ROTATIONS, -1, -1):
        path = (
            NOTES_ACTION_LOG
            if n == 0
            else NOTES_ACTION_LOG.with_name(f"{NOTES_ACTION_LOG.name}.{n}")
        )
        try:
            info = path.stat()
        except OSError:
            continue
        files.append((info.st_ino, _whole_lines(path, info.st_size), info.st_mtime))
    offset = cursor.get("offset")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        offset = 0
    first = 0
    for index, (inode, size, _) in enumerate(files):
        if inode == cursor.get("inode") and offset <= size:
            first = index
            break
    else:
        offset = 0
    waiting = [
        (size - (offset if index == first else 0), mtime)
        for index, (_, size, mtime) in enumerate(files)
        if index >= first
    ]
    unsent = sum(count for count, _ in waiting)
    written = next((mtime for count, mtime in waiting if count > 0), None)
    return unsent, written


def _ago(seconds: float | None) -> str:
    if seconds is None:
        return "never"
    seconds = max(0, int(seconds))
    if seconds < 120:
        return f"{seconds} s ago"
    if seconds < 7200:
        return f"{seconds // 60} min ago"
    return f"{seconds // 3600} h ago"


def _age(text, now: float) -> float | None:
    moment = parse_utc(text)
    return None if moment is None else now - moment


def notes_health(env: dict[str, str]) -> dict:
    """The Operator queue's /notes/v1/health, signed as the SERVER principal.  Raises the client's NotesError."""
    scripts = str(Path(__file__).resolve().parent)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from simple_tools import (
        notes_client as NC,
    )  # the shipped runtime carries it;  imported only on the server

    return NC.operator_client(env).health()


def check_notes(
    report: Report,
    host: str,
    env: dict[str, str],
    runner: Callable = subprocess.run,
    *,
    network: bool = True,
    health: Callable[[dict[str, str]], dict] = notes_health,
    clock: Callable[[], float] = time.time,
) -> None:
    """The Notes service rows Muster shows (category `service`):  on the Mac the runner's LaunchAgent and its last poll,
    and the action log;  on the server the Operator queue's health, read with the SERVER key."""
    now = clock()
    base = {"category": "service"}
    if host == "mac":
        job = launchd_job(NOTES_RUNNER_LABEL, runner)
        state = read_json_file(NOTES_RUNNER_STATE) or {}
        polled = _age(state.get("last_poll_at"), now)
        error = str(state.get("last_error") or "")[:160]
        fields = dict(base, tool="notes-runner")
        if job is None:
            report.add(
                "notes:runner",
                "WARN",
                "launchctl could not be read",
                state="unknown",
                reason="launchctl",
                **fields,
            )
        elif not job.get("loaded"):
            report.add(
                "notes:runner",
                "FAIL",
                f"{NOTES_RUNNER_LABEL} is not loaded, so cloud and server seats cannot write Apple Notes",
                state="missing",
                reason="not loaded",
                **fields,
            )
        elif polled is None or polled > NOTES_POLL_STALE_S:
            detail = f"loaded ({job.get('state') or 'unknown state'}) but last polled the Operator {_ago(polled)}"
            report.add(
                "notes:runner",
                "WARN",
                detail + (f";  last error:  {error}" if error else ""),
                state="stale",
                reason="not polling",
                **fields,
            )
        else:
            handled = int(state.get("handled") or 0)
            report.add(
                "notes:runner",
                "OK",
                f"polling (last {_ago(polled)}), {handled} requests run",
                state="current",
                **fields,
            )
        fields = dict(base, tool="notes-log")
        try:
            size = NOTES_ACTION_LOG.stat().st_size
        except OSError:
            report.add(
                "notes:action-log",
                "WARN",
                "no action log yet (apple-notes-coding.sh has not run since it gained one)",
                state="unknown",
                reason="absent",
                **fields,
            )
            return
        cursor = state.get("log") if isinstance(state.get("log"), dict) else {}
        unsent, written = _notes_unsent(cursor)
        shipped = _age(state.get("log_shipped_at"), now)
        # The runner sends new lines every pass (25 s at most), so lines written in the last few minutes are not late.
        waited = None if written is None else now - written
        # Only an error from shipping the log ("log:  ..."), and only one newer than the last send, says why it stalled.
        erred = _age(state.get("last_error_at"), now)
        log_error = (
            error
            if error.startswith("log:")
            and erred is not None
            and (shipped is None or erred < shipped)
            else ""
        )
        if (
            unsent
            and (shipped is None or shipped > NOTES_LOG_STALE_S)
            and (waited is None or waited > NOTES_POLL_STALE_S)
            and job
            and job.get("loaded")
        ):
            report.add(
                "notes:action-log",
                "WARN",
                f"{unsent} bytes not yet sent to the Operator (last sent {_ago(shipped)})"
                + (f";  last error ({_ago(erred)}):  {log_error}" if log_error else ""),
                state="stale",
                reason="unsent",
                **fields,
            )
        else:
            report.add(
                "notes:action-log",
                "OK",
                f"{size} bytes;  sent to the Operator {_ago(shipped)}",
                state="current",
                **fields,
            )
        return
    if host != "server":
        return
    fields = dict(base, tool="notes-queue")
    if not network:
        report.add(
            "notes:queue",
            "WARN",
            "not checked (--no-network)",
            state="unknown",
            reason="no network",
            **fields,
        )
        return
    try:
        data = health(env)
    except Exception as exc:  # noqa: BLE001 - a failed probe is a row, never a crash
        code = getattr(exc, "code", type(exc).__name__)
        message = str(getattr(exc, "message", "") or "")[:200]
        status, state_name = (
            ("WARN", "unknown") if code == "not_configured" else ("FAIL", "missing")
        )
        report.add(
            "notes:queue",
            status,
            f"the Operator notes queue:  {code}{(':  ' + message) if message else ''}",
            state=state_name,
            reason=str(code),
            **fields,
        )
        return
    polled = _age(data.get("runner_polled_at"), now)
    oldest = data.get("oldest_queued_seconds")
    counts = f"{data.get('queued', 0)} queued, {data.get('running', 0)} running"
    if polled is None or polled > NOTES_POLL_STALE_S:
        report.add(
            "notes:queue",
            "WARN",
            f"{counts};  the Mac runner last polled {_ago(polled)}",
            state="stale",
            reason="runner silent",
            **fields,
        )
    elif isinstance(oldest, int) and oldest > NOTES_QUEUE_STALE_S:
        report.add(
            "notes:queue",
            "WARN",
            f"{counts};  the oldest has waited {_ago(oldest).replace(' ago', '')}",
            state="stale",
            reason="backlog",
            **fields,
        )
    else:
        report.add(
            "notes:queue",
            "OK",
            f"{counts};  the Mac runner polled {_ago(polled)}",
            state="current",
            **fields,
        )


# --- AFC-1083:  the Zulip listener ---------------------------------------------------------------

LISTENER_CONTAINER = "eavesdropper"
LISTENER_CHECK = "listener:running"
# A deploy replaces the container, which is then gone or starting for under a minute.
LISTENER_RETRY_S = 45
# Three, so a container caught in the seconds between two crashes is read again.
LISTENER_READINGS = 3
OWNER_MENTION = "@**Jay Wedgeworth|1211974**"
LISTENER_DOWN = "**The Zulip listener is down, so Zulip messages are not waking any agent.**"
# Every state docker gives a container, other than running.
STOPPED_STATES = frozenset({"created", "paused", "restarting", "removing", "exited", "dead"})


def listener_state(runner: Callable = subprocess.run) -> tuple[str, str, bool]:
    """(status, words, whether a second reading soon could differ) for the listener's container.

    Docker is read, not the listener's address, so a proxy or network fault is never called a dead
    listener.  The words carry no counter or age, so a standing failure reads the same every run."""
    argv = ["docker", "ps", "--all", "--filter", f"name=^/?{LISTENER_CONTAINER}$"]
    try:
        result = runner(
            [*argv, "--format", "{{.State}}\t{{.Status}}"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return "WARN", f"docker could not be read ({type(exc).__name__})", False
    if result.returncode != 0:
        return "WARN", f"docker could not be read (exit {result.returncode})", False
    records = (result.stdout or "").strip().splitlines()
    if not records:
        return "FAIL", "its container is missing", True
    # One record, `state<TAB>status`.  Anything else is not evidence that the listener is up.
    state, _, status = records[0].partition("\t")
    if len(records) == 1 and status and state in STOPPED_STATES:
        return "FAIL", f"its container is {state}", True
    if len(records) != 1 or state != "running" or not status.startswith("Up "):
        return "WARN", "docker's answer has a shape this check does not know", False
    if "(unhealthy)" in status:
        return "FAIL", "its container runs but fails its health check", True
    if "(health: starting)" in status:
        return "WARN", "its container is starting", True
    return "OK", "its container is running", False


def check_listener(
    report: Report,
    host: str,
    runner: Callable = subprocess.run,
    *,
    confirm: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """One server row for the listener that wakes every agent.

    With `confirm` (a run that posts), a reading that could soon change is taken again, up to
    LISTENER_READINGS in all, so an ordinary deploy is not reported:  a container that is missing,
    stopped, unhealthy or starting.  Docker that cannot be read, or an answer of an unknown shape,
    ends the readings.  A healthy reading clears the ones before it;  nothing else does, so a failure
    followed by a starting container or an unreadable docker is still a failure.  A run that only
    prints its rows never waits."""
    if host != "server":
        return
    status, words, may_change = listener_state(runner)
    failure = words if status == "FAIL" else None
    readings = 1
    while confirm and may_change and readings < LISTENER_READINGS:
        sleep(LISTENER_RETRY_S)
        status, words, may_change = listener_state(runner)
        failure = words if status == "FAIL" else failure
        readings += 1
    if status == "WARN" and failure:
        status, words = "FAIL", failure
    report.add(
        LISTENER_CHECK,
        status,
        f"the Zulip listener:  {words}",
        state={"OK": "current", "WARN": "unknown", "FAIL": "missing"}[status],
        category="service",
        tool="listener",
        **({} if status == "OK" else {"reason": words}),
    )


# --- AFC-1083:  Sentry monitor alerts ------------------------------------------------------------

SENTRY_ALERTS_CHECK = "sentry:monitor-alerts"
SENTRY_READ_FOLDER = "/fleet-doctor-sentry"
SENTRY_READ_NAME = "SENTRY_MONITOR_READ_TOKEN"


class SentryReadUnavailable(Exception):
    """Why Sentry could not be asked, in words that never carry a value."""


class SentryTokenRejected(Exception):
    """Sentry refused the read token itself.  It stays refused until a person replaces it."""

    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status


def sentry_monitor_coverage(env: dict[str, str]):
    """Which live monitors have no alert route to Zulip, read with the doctor's own read-only token."""
    client = shared_client()
    if client is None:
        raise SentryReadUnavailable("the shared Infisical client is not importable")
    audit = str(Path(__file__).resolve().parent / "cron-monitor-audit")
    if audit not in sys.path:
        sys.path.insert(0, audit)
    from cron_monitor_audit import coverage
    from cron_monitor_audit.errors import SentryRejected

    scoped = dict(env)
    scoped[client.ENV_READ_PATHS] = SENTRY_READ_FOLDER
    account = DOCTOR_TOKEN_ACCOUNTS[("ai-fleet-coordinator", SENTRY_READ_FOLDER)]
    token, status = client.token_from_store(account, scoped, HOME)
    if not token:
        raise SentryReadUnavailable(f"the {account} service-token store is unavailable ({status})")
    project = client.infisical_project_id(scoped, HOME, "ai-fleet-coordinator")
    values = client.fetch_project(
        project,
        SENTRY_READ_FOLDER,
        scoped,
        token=token,
        names=(SENTRY_READ_NAME,),
        timeout=30,
    )
    read_token = values.get(SENTRY_READ_NAME, "").strip()
    if not read_token:
        raise SentryReadUnavailable(
            f"{SENTRY_READ_NAME} is empty or missing in {SENTRY_READ_FOLDER}"
        )
    try:
        return coverage.read(read_token)
    except SentryRejected as exc:
        raise SentryTokenRejected(exc.status) from None


def check_sentry_alerts(
    report: Report,
    host: str,
    env: dict[str, str],
    *,
    network: bool = True,
    read: Callable = sentry_monitor_coverage,
) -> None:
    """One server row:  every live Sentry monitor, the listener's above all, has a route to Zulip."""
    if host != "server" or not network:
        return
    row = {"category": "service", "tool": "sentry"}
    try:
        found = read(env)
    except SentryTokenRejected as exc:
        # A warning is never posted, so a refused token fails:  nobody would learn the watch stopped.
        why = (
            f"Sentry refused {SENTRY_READ_NAME} (HTTP {exc.status}), so monitor alert routes are"
            f" not watched;  replace it in Infisical AI Fleet Coordinator prod {SENTRY_READ_FOLDER}"
        )
        report.add(SENTRY_ALERTS_CHECK, "FAIL", why, state="missing", reason=why, **row)
        return
    except Exception as exc:  # noqa: BLE001
        # Unread is unknown, never covered.  Only this file's own words or a class name:  another
        # error's message can carry a response body.
        cause = str(exc) if isinstance(exc, SentryReadUnavailable) else type(exc).__name__
        why = f"Sentry alert routes could not be read:  {cause}"
        report.add(SENTRY_ALERTS_CHECK, "WARN", why, state="unknown", reason=why, **row)
        return
    problems = [found.listener] if found.listener else []
    if found.uncovered:
        more = len(found.uncovered) - 4
        named = ", ".join(found.uncovered[:4]) + (f" and {more} more" if more > 0 else "")
        problems.append(f"no alert route to Zulip for {named}")
    if problems:
        why = (
            ";  ".join(problems)
            + " (docs/protocols/simple-tools-listener.md, Sentry Alerts To Zulip)"
        )
        report.add(SENTRY_ALERTS_CHECK, "FAIL", why, state="missing", reason=why, **row)
        return
    words = f"all {found.monitors} live Sentry monitors have an alert route to Zulip"
    report.add(SENTRY_ALERTS_CHECK, "OK", words, state="current", **row)


# --- AFC-1089:  the credential renewal job --------------------------------------------------------

RENEWAL_RELATIVE = ".local/state/fleet-tools/credential-renewal.json"  # under HOME, server only
RENEWAL_PREFIX = "credential-renewal:"
# The job runs hourly;  a status older than this (two missed runs) means the job itself stopped.
RENEWAL_MAX_AGE = 3 * 3600 + 15 * 60
# The words of a warning the owner is told once, as a notice, not every run (post_notices).
RENEWAL_NOTICE_WORDS = "expires within 30 days and code cannot renew it"


def check_credential_renewal(report: Report, host: str, now: float | None = None) -> None:
    """Rows from the renewal job's status file (scripts/operator/linear_tokens/credential_renewal.py).

    A renewal that failed, a credential code cannot renew that expires within a week, and a job that
    stopped reporting are FAIL rows, so the doctor's change posting tells the owner once.  The words
    are fixed (no day counts), so a standing failure reads the same every run and is not posted again."""
    if host != "server":
        return
    now = time.time() if now is None else now
    doc = read_json_file(HOME / RENEWAL_RELATIVE)
    rows = doc.get("rows") if isinstance(doc, dict) else None
    checked = doc.get("checked_at") if isinstance(doc, dict) else None
    if not isinstance(rows, list) or not isinstance(checked, (int, float)):
        report.add(
            f"{RENEWAL_PREFIX}job",
            "WARN",
            "the credential renewal job has not reported yet",
            state="unknown",
            category="credential-renewal",
        )
        return
    if now - checked > RENEWAL_MAX_AGE:
        report.add(
            f"{RENEWAL_PREFIX}job",
            "FAIL",
            "the credential renewal job stopped reporting",
            state="stale",
            category="credential-renewal",
            reason="no run in over three hours",
        )
        return
    report.add(
        f"{RENEWAL_PREFIX}job",
        "OK",
        "the credential renewal job reported",
        state="current",
        category="credential-renewal",
    )
    malformed = 0
    for row in rows:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("credential"), str)
            or row.get("status") not in ("ok", "warning", "failed")
            or not isinstance(row.get("renewable"), bool)
        ):
            malformed += 1
            continue
        status = row["status"]
        if status == "ok":
            continue
        renewable = row.get("renewable") is True
        notice = False
        if row.get("why") == "crashed":
            words, level = "the credential renewal job crashed;  see its journal", "FAIL"
        elif row.get("why") == "expired_live":
            words, level = "has expired, and the registry still calls it live", "FAIL"
        elif row.get("why") == "mirror_down":
            words, level = "the Operator's Linear comment mirror is not running", "FAIL"
        elif row.get("why") == "mirror_reloading":
            words, level = (
                "the Linear comment mirror stopped;  the listener was asked to rebuild it",
                "WARN",
            )
        elif row.get("why") == "mirror_unreadable":
            words, level = "the Linear comment mirror's state could not be read", "WARN"
        elif row.get("why") == "cert_unreadable":
            words, level = "its certificate's end date could not be read", "WARN"
        elif row.get("why") == "signed_out":
            words, level = "is signed out;  a person has to sign in again", "FAIL"
        elif row.get("why") == "partial_renewal":
            words, level = "a new credential was stored but a later renewal step failed", "FAIL"
        elif row.get("why") == "unreadable_sidecar":
            words, level = "its Infisical metadata sidecar cannot be read", "FAIL"
        elif row.get("why") == "check_failed":
            # An unknown sign-in is paged like a confirmed sign-out:  only FAIL rows are posted.
            words, level = "its sign-in status check did not finish", "FAIL"
        elif row.get("why") == "rejected":
            words, level = "its service rejects it, so it must be replaced", "FAIL"
        elif row.get("why") == "probe_unknown":
            words, level = "its check with its service did not finish", "WARN"
        elif row.get("why") == "unreadable_expiry":
            words, level = "the registry calls it live but states no readable expiry", "WARN"
        elif row.get("why") == "unreadable":
            words, level = "could not be read, so its expiries are not checked", "WARN"
        elif row.get("why") == "short_grant":
            words, level = "has under a day left (a short grant, or its last day)", "WARN"
        elif row.get("why") == "stale_registry":
            words, level = "the registry calls it live but its grant has expired", "WARN"
        elif status == "failed":
            words = (
                "renewal failed;  the last known good credential is kept"
                if renewable
                else "expires within 7 days and code cannot renew it"
            )
            level = "FAIL"
        else:
            words, level, notice = RENEWAL_NOTICE_WORDS, "WARN", True
        if status == "failed" and row.get("repeated") is True:
            # A check that stayed unfinished for hours (credential_renewal.carry_failures):  the
            # watch has stopped, which nobody would learn from a warning.
            words, level, notice = f"{words}, for hours in a row", "FAIL", False
        elif status == "failed" and level != "FAIL":
            # A failure held through a reading that did not finish (carry_failures):  a failed row
            # is never a warning, or the failing set would read as an all-clear.
            words, level, notice = f"{words}, and it was failing before", "FAIL", False
        report.add(
            f"{RENEWAL_PREFIX}{row['credential']}",
            level,
            words,
            state="stale",
            category="credential-renewal",
            reason=words,
        )
        if notice:
            report.notices.add(f"{RENEWAL_PREFIX}{row['credential']}")
    if malformed:
        # A row the doctor cannot read is reported, never dropped, so nothing leaves the watch quietly.
        report.add(
            f"{RENEWAL_PREFIX}status-file",
            "FAIL",
            "the credential renewal status has rows the doctor cannot read",
            state="stale",
            category="credential-renewal",
            reason="malformed rows",
        )


# --- AFC-1103:  wakes that fail or wait, notices, repeated unknowns and the listener cadence ------

WAKES_PREFIX = "wakes:"
# A seat with at least this many dead deliveries in the window is named.  Report only:  nothing
# here retries, expires or assigns a wake.
WAKE_DEAD_MIN = 5
WAKE_WINDOW_S = 24 * 3600
# A wake held for review longer than this is named;  only a person routes it (owner, Dec 10, 2026).
HELD_MAX_AGE_S = 24 * 3600
# A seat's receipt log is read backward in blocks of this size until a receipt older than the
# window is seen (receipts are appended in time order), so a busy day is never cut short.
WAKE_LOG_BLOCK = 1024 * 1024
# A guard against a runaway file only:  far more than any seat writes in a day.
WAKE_LOG_MAX = 256 * 1024 * 1024
# AFC-1115.  The router's installed release (`current`, a link to releases/<sha>) and its unit,
# whose ExecStart runs that release, both under HOME.  A release that went live inside the window
# starts the window, so a failure its release fixed stops naming the seat at the next run instead
# of a day later.  The link changes only when a release is promoted or rolled back, never on a
# restart, so a restart of the same release keeps the whole window.
WAKE_RELEASE_LINK = ".local/share/afc-wake-router/current"
WAKE_ROUTER_UNIT = ".config/systemd/user/afc-wake-router.service"
WAKE_RELEASE_RE = re.compile(r"releases/([0-9a-f]{40})/scripts/simple-chat")


def _wake_tools():
    """The router's own modules (seat table, queue folders, held wakes), or None."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        from simple_tools import wake_router, wake_service
    except Exception:  # noqa: BLE001
        return None
    return wake_service, wake_router


def wake_release_since(home: Path) -> float | None:
    """When the wake router's running release went live (AFC-1115), or None when that cannot be
    told.

    It is the earlier of when `current` was last pointed at its release (the link's own time) and
    when that release's folder was made, and only while the installed unit runs that same release:
    a link and a unit that disagree, or either unreadable, is no answer, and the doctor keeps its
    whole window.  A restart touches neither time.  Pointing `current` at the same release again,
    as a failed upgrade's rollback does, moves the link's time but not the folder's, so it does not
    restart the count either."""
    link = home / WAKE_RELEASE_LINK
    try:
        target = os.readlink(link)
        info = os.lstat(link)
        unit = (home / WAKE_ROUTER_UNIT).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    match = re.fullmatch(r"releases/([0-9a-f]{40})", target)
    if match is None or set(WAKE_RELEASE_RE.findall(unit)) != {match.group(1)}:
        return None
    try:
        made = os.lstat(link.parent / target).st_mtime
    except OSError:
        return None
    return float(min(info.st_mtime, made))


def recent_receipts(log: Path, since: float) -> list[dict]:
    """The router receipts in a seat's `wakes.jsonl` from `since` on.

    The file is read backward a block at a time until its first whole line in what was read is
    older than `since` (or the file starts), so every receipt of the window is counted."""
    try:
        with open(log, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            start = size = fh.tell()
            data = b""
            while start > 0 and size - start < WAKE_LOG_MAX:
                end, start = start, max(0, start - WAKE_LOG_BLOCK)
                fh.seek(start)
                data = fh.read(end - start) + data  # only the newly reached block is read
                first = data.split(b"\n", 2)[1 if start else 0] if b"\n" in data else b""
                try:
                    at = json.loads(first).get("at")
                except (ValueError, AttributeError):
                    at = None
                if isinstance(at, (int, float)) and at < since:
                    break
    except OSError:
        return []
    out = []
    for line in data.decode("utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        at = row.get("at") if isinstance(row, dict) else None
        if isinstance(at, (int, float)) and at >= since and row.get("test") is not True:
            out.append(row)
    return out


def check_wake_router(
    report: Report, host: str, now: float | None = None, env: Mapping[str, str] | None = None
) -> None:
    """Server rows for each seat whose wakes keep dying, or whose held wakes are old (AFC-1103).

    Seat names and fixed words only:  no topic, sender or message text.  These are warnings the
    owner is told about once (post_notices), because only a person routes a held wake and a seat's
    failing last mile is fixed in its own code.  A seat with neither adds no row."""
    if host != "server":
        return
    now = time.time() if now is None else now
    tools = _wake_tools()
    if tools is None:
        report.add(
            f"{WAKES_PREFIX}router",
            "WARN",
            "the wake router's modules could not be loaded, so failed and held wakes are not read",
            state="unknown",
            category="service",
            tool="wake-router",
        )
        return
    wake_service, wake_router = tools
    env = dict(os.environ if env is None else env)
    # Dead wakes count from the later of a day ago and when the running release went live
    # (AFC-1115):  a release that fixed a seat's last mile clears its row at the next run.
    since, span = now - WAKE_WINDOW_S, "in the last day"
    live = wake_release_since(HOME)
    if live is not None and since < live <= now:
        since, span = live, "since the running wake router release went live"
    for seat in sorted(wake_service.BUILDERS):
        try:
            state = Path(wake_service.seat_state(seat, env))
        except Exception:  # noqa: BLE001, S112  (a seat this host cannot place has no queue here)
            continue
        receipts = recent_receipts(state / "wakes.jsonl", since)
        dead = sum(1 for r in receipts if r.get("status") == "dead")
        # A wake handed over without proof keeps status "delivered" with `delivered: null`.
        delivered = sum(
            1 for r in receipts if r.get("delivered") is True or r.get("status") == "delivered"
        )
        if dead >= WAKE_DEAD_MIN:
            words = (
                f"has had repeated failed wake deliveries {span}"
                if delivered
                else f"has had repeated failed wake deliveries and none delivered {span}"
            )
            check = f"{WAKES_PREFIX}{seat}:failing"
            report.add(
                check,
                "WARN",
                words,
                state="stale",
                category="service",
                tool="wake-router",
                reason=words,
            )
            report.notices.add(check)
        try:
            held = wake_router.read_held(state, now)
        except Exception:  # noqa: BLE001
            held = []
        # AFC-1115:  a wake whose chat was refused the model's sign-in waits until someone signs
        # in on that chat's host, so the host is named at once, whatever the wake's age.  The host
        # is the registry's location word (such as "mac"), never an address.
        sign_in_reason = getattr(wake_router, "HELD_SIGN_IN", None)
        sign_in = {
            h
            for h in range(len(held))
            if sign_in_reason is not None and held[h].get("reason") == sign_in_reason
        }
        hosts = {str(held[h].get("host") or "") for h in sign_in}
        named = {w if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", w) else "unknown" for w in hosts}
        for where in sorted(named):
            words = (
                f"has wakes held because the model sign-in was refused on the {where} host;"
                "  sign the CLI in there (or unlock its login Keychain), and each goes at its"
                " next try"
            )
            check = f"{WAKES_PREFIX}{seat}:sign-in:{where}"
            report.add(
                check,
                "WARN",
                words,
                state="stale",
                category="service",
                tool="wake-router",
                reason=words,
            )
            report.notices.add(check)
        old = [
            h
            for i, h in enumerate(held)
            if i not in sign_in  # named above:  a sign-in, not a person, lets those go
            and isinstance(h.get("age_seconds"), int)
            and h["age_seconds"] >= HELD_MAX_AGE_S
        ]
        if old:
            words = (
                "has wakes held for review for over a day;  a person routes them"
                " (`simple-chat wake-router held`)"
            )
            check = f"{WAKES_PREFIX}{seat}:held"
            report.add(
                check,
                "WARN",
                words,
                state="stale",
                category="service",
                tool="wake-router",
                reason=words,
            )
            report.notices.add(check)


NOTICE_STATE = HOME / ".local/state/fleet-tools-doctor-notices.json"


def post_notices(
    report: Report, runner: Callable = subprocess.run, path: Path | None = None
) -> bool:
    """Tell the owner once about each new notice row (a credential within 30 days of its end, a seat
    whose wakes keep failing, old held wakes), in one post with no tag.  A notice is told again only
    after it went away and came back.  Its own state file, so the failure posting is untouched."""
    path = path or NOTICE_STATE
    try:
        told = json.loads(path.read_text()).get("told")
    except (OSError, ValueError, AttributeError):
        told = None
    told = set(told) if isinstance(told, list) else set()
    current = {
        r["check"]: r for r in report.rows if r["check"] in report.notices and r["status"] == "WARN"
    }
    new = sorted(set(current) - told)
    lines = notice_lines(new, current)

    def keep(names: set[str]) -> None:
        try:
            write_report(path, {"told": sorted(names)})  # atomic, 0600 in a 0700 folder
        except (OSError, ValueError):
            pass  # unrecorded:  the notice may be told again, never lost or crashing the run

    if not new:
        if told - set(current):
            keep(told & set(current))
        return False
    body = (
        f"fleet-tools-doctor on {os.uname().nodename}:  {len(new)} new notice{'s' if len(new) != 1 else ''}"
        " (told once;  nothing is failing yet).\n" + "\n".join(lines)
    )
    argv = [
        sys.executable,
        str(Path(__file__).with_name("service_zulip.py")),
        "--service",
        "doctor",
        "post",
        body,
    ]
    try:
        result = runner(argv, capture_output=True, text=True, timeout=60, check=False)
    except OSError:
        return False
    except subprocess.SubprocessError:
        keep(
            (told & set(current)) | set(new)
        )  # it may have landed:  never post the same notice twice
        return False
    if result.returncode != 0:
        return False
    keep((told & set(current)) | set(new))
    return True


# AFC-1115.  The service sender refuses a whole post when any of it looks like a secret, or when
# it is over 10,000 characters, and a refused post is never recorded as told, so one such line kept
# every notice from ever being posted (the notice file was never written).  Each line is checked on
# its own:  a line that looks like a secret keeps its fixed words and withholds the check's name,
# and the list stops well short of the size limit.
NOTICE_WITHHELD = "(a check whose name looks like a secret, withheld)"
NOTICE_MAX_CHARS = 8000


def _looks_secret(text: str) -> bool:
    """Whether the outbound scanner the service sender runs would refuse this text.  A scanner that
    cannot be loaded refuses everything, as the sender does."""
    try:
        spec = importlib.util.spec_from_file_location(
            "doctor_notice_scan", Path(__file__).with_name("simple_tools") / "secretscan.py"
        )
        scanner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scanner)
        return bool(scanner.scan(text, known=[]))
    except Exception:  # noqa: BLE001
        return True


def notice_lines(names: list[str], rows: Mapping[str, Mapping]) -> list[str]:
    """One line per new notice for post_notices, each safe for the service sender on its own."""
    lines: list[str] = []
    used = 0
    for index, name in enumerate(names):
        detail = str(rows[name].get("detail") or "")
        line = f"- {name}: {detail}"
        if _looks_secret(line):
            line = f"- {NOTICE_WITHHELD}: {detail}"
            if _looks_secret(line):
                line = f"- {NOTICE_WITHHELD}"
        if used + len(line) + 1 > NOTICE_MAX_CHARS:
            lines.append(f"- and {len(names) - index} more;  see the doctor's journal")
            break
        lines.append(line)
        used += len(line) + 1
    return lines


UNKNOWN_STATE = HOME / ".local/state/fleet-tools-doctor-unknown.json"
# A check whose source cannot be read is a warning at first, and a failure once it has stayed
# unread this long (about six hourly runs), so a watch that quietly stopped is posted.
UNKNOWN_ESCALATE = {SENTRY_ALERTS_CHECK: 5.5 * 3600, f"{WAKES_PREFIX}router": 5.5 * 3600}


def escalate_unknown(report: Report, now: float | None = None, path: Path | None = None) -> None:
    """Turn a WARN row of UNKNOWN_ESCALATE into FAIL once it has been WARN that long.  Only the
    scheduled run (--post) calls this, so a run by hand never moves the clock."""
    now = time.time() if now is None else now
    path = path or UNKNOWN_STATE
    try:
        since = json.loads(path.read_text())
    except (OSError, ValueError):
        since = {}
    since = since if isinstance(since, dict) else {}
    kept = {}
    for row in report.rows:
        limit = UNKNOWN_ESCALATE.get(row["check"])
        if limit is None or row["status"] != "WARN":
            continue
        first = since.get(row["check"])
        first = first if isinstance(first, (int, float)) and first <= now else now
        kept[row["check"]] = int(first)
        if now - first >= limit:
            row["status"] = "FAIL"
            row["state"] = "missing"
            row["detail"] = f"{row['detail']} (unread for hours in a row)"
            row["reason"] = row["detail"]
    try:
        write_report(path, kept)  # atomic, 0600 in a 0700 folder
    except (OSError, ValueError):
        pass


@contextlib.contextmanager
def state_lock():
    """One posting run at a time:  the hourly run and the listener run share STATE."""
    lock = STATE.with_name(STATE.name + ".lock")
    with ExitStack() as stack:
        try:
            lock.parent.mkdir(parents=True, exist_ok=True)
            fh = stack.enter_context(open(lock, "a"))
            fcntl.flock(fh, fcntl.LOCK_EX)
        except OSError:
            pass  # no lock file:  post as before, unlocked
        yield


def standing_report(fresh: Report) -> Report:
    """The last posted failing set, with each check that `fresh` read replaced by its new row.

    The listener run reads one check;  posting its row alone would post the all-clear for every
    other standing failure.  So the other lines are kept exactly as posted, and only the checks it
    read move."""
    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        state = {}
    state = state if isinstance(state, dict) else {}
    lines = [str(x) for x in state.get("failing") or [] if isinstance(x, str)]
    checks = sorted(
        (str(c) for c in state.get("checks") or [] if isinstance(c, str)), key=len, reverse=True
    )
    fresh_checks = {r["check"] for r in fresh.rows}
    merged = Report()
    for line in lines:
        check = next((c for c in checks if line.startswith(c + ": ")), None)
        if check is None:
            # A state file without a matching check name (an older one):  keep the line as
            # posted, never drop it, or the merged set would read as an all-clear.
            check = line.split(": ", 1)[0] if ": " in line else line
        if check in fresh_checks:
            continue
        merged.add(check, "FAIL", line[len(check) + 2 :])
    merged.rows.extend(fresh.rows)
    return merged


def run_listener_only(args, runner: Callable = subprocess.run) -> tuple[Report, int]:
    """`--listener-only`:  the listener check alone, for the 10-minute timer (AFC-1083 asked for a
    check every few minutes).  With --post it posts through the same change posting as the hourly
    run, merged with the standing failing set, so the two runs never undo each other."""
    host = host_kind()
    report = Report()
    check_listener(report, host, runner, confirm=args.post)
    if args.post and host == "server":
        with state_lock():
            post_changes(standing_report(report), runner)
    for row in report.rows:
        print(f"{row['status']:<4}  {row['check']:<28} {row['detail']}")
    return report, 1 if report.failed else 0


CRASH_STATE = HOME / ".local/state/fleet-tools-doctor-crash.json"
# The 10-minute listener run keeps its own record, so neither run hides the other's crash.
LISTENER_CRASH_STATE = HOME / ".local/state/fleet-tools-doctor-listener-crash.json"
CRASHED = 70  # EX_SOFTWARE:  outside the unit's SuccessExitStatus, so a crash is a failed unit


def post_crash(
    exc: BaseException,
    runner: Callable | None = None,
    path: Path | None = None,
    kind: str = "hourly run",
) -> None:
    """Tell the owner once that the doctor itself crashed.  The class name and the run kind only:
    a message can carry a response body.  The next run of that kind that completes with --post
    clears it."""
    runner = runner or subprocess.run
    path = path or CRASH_STATE
    name = type(exc).__name__
    try:
        if json.loads(path.read_text()).get("crash") == name:
            return
    except (OSError, ValueError, AttributeError):
        pass
    unit = "fleet-tools-doctor-listener" if kind == "listener run" else "fleet-tools-doctor"
    body = (
        f"fleet-tools-doctor ({kind}) on {os.uname().nodename} crashed ({name}), so its checks"
        f" did not run;  see the {unit} journal."
    )
    argv = [
        sys.executable,
        str(Path(__file__).with_name("service_zulip.py")),
        "--service",
        "doctor",
        "post",
        body,
    ]
    try:
        result = runner(argv, capture_output=True, text=True, timeout=60, check=False)
        if result.returncode == 0:
            write_report(path, {"crash": name, "kind": kind})  # atomic, 0600 in a 0700 folder
    except (OSError, ValueError, subprocess.SubprocessError):
        # The crash is already in the journal and the exit status (70);  a lost post is retried
        # by the next crash, because nothing was recorded as told.
        pass


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # Each run kind has its own crash record:  the listener run never reaches the full run's checks,
    # so it neither clears nor fills the full run's record.
    listener = "--listener-only" in argv
    record = LISTENER_CRASH_STATE if listener else CRASH_STATE
    try:
        code = run(argv)[1]
    except Exception as exc:  # noqa: BLE001
        print(f"fleet-tools-doctor:  crashed ({type(exc).__name__})", file=sys.stderr)
        if "--post" in argv:
            post_crash(exc, path=record, kind="listener run" if listener else "hourly run")
        return CRASHED
    if "--post" in argv:
        record.unlink(missing_ok=True)
    return code


# --- AFC-461:  the document, the server route and the report file -------------------------------


def finalize_rows(report: Report, host: str) -> None:
    """Give every row the AFC-461 fields, so a reader never has to guess.  A row that set no state
    takes it from its status;  seat and MCP rows are the harness, which Muster leaves out."""
    for row in report.rows:
        check = row["check"]
        if "state" not in row:
            row["state"] = STATE_FOR_STATUS.get(row["status"], "unknown")
        if "category" not in row:
            if check.startswith(("seat:", "mcp:", "mcp-start:")):
                row["category"] = "harness"
            else:
                row["category"] = "fleet-tool"
        for field in ROW_FIELDS:
            row.setdefault(field, None)


def doctor_commit() -> str | None:
    return git_try(Path(__file__).resolve().parent, "rev-parse", "HEAD")


def host_document(
    report: Report, host: str, expected: dict, network: bool, updater: dict | None
) -> dict:
    """The --json document:  `ok` and `checks` first (the original contract), then the AFC-461 fields."""
    doc = {
        "ok": not report.failed,
        "checks": report.rows,
        "schemaVersion": SCHEMA_VERSION,
        "host": host,
        "hostname": os.uname().nodename,
        "generatedAt": utc_now(),
        "doctorCommit": doctor_commit(),
        "network": network,
        "expected": expected,
        "policy": {"vendorCurrency": VENDOR_CURRENCY_POLICY},
    }
    if updater is not None:
        doc["updater"] = updater
    return doc


def expected_server_checks() -> list[str]:
    checks = ["runtime"] + [f"updater:{unit}" for unit in SERVER_TIMERS]
    checks += [f"tool:{name}" for name in (*SERVER_WRAPPERS, "fleetlink")]
    return checks


def unreachable_server(error: str) -> dict:
    """The server's half when it could not be read:  every row it would have is `unknown`, with why."""
    rows = [
        {
            "check": check,
            "status": "WARN",
            "detail": error,
            "state": "unknown",
            "category": "fleet-tool",
            "tool": check.split(":", 1)[1] if check.startswith("tool:") else None,
            "installed": None,
            "expectedRev": None,
            "behindCommits": None,
            "reason": error,
        }
        for check in expected_server_checks()
    ]
    for entry in TOOL_REGISTRY:
        if entry.get("server"):
            rows.append(
                {
                    "check": f"tool:{entry['name']}",
                    "status": "WARN",
                    "detail": error,
                    "state": "unknown",
                    "category": entry["kind"],
                    "tool": entry["name"],
                    "required": entry["server"] == REQUIRED,
                    "path": None,
                    "version": None,
                    "latest": None,
                    "latestSource": None,
                    "basis": None,
                    "installed": None,
                    "expectedRev": None,
                    "behindCommits": None,
                    "reason": error,
                }
            )
    return {
        "host": "server",
        "reachable": False,
        "error": error,
        "schemaVersion": SCHEMA_VERSION,
        "ok": None,
        "checks": rows,
    }


# What an ssh failure may say in the report:  a fixed phrase per known class, never ssh's own text
# (which can carry host names and addresses).
SSH_ERRORS = (
    ("permission denied", "the server refused the key"),
    ("host key verification failed", "the server's host key is not trusted"),
    ("timed out", "the connection timed out"),
    ("connection refused", "the connection was refused"),
    ("could not resolve hostname", "the host name did not resolve"),
    ("no route to host", "there is no route to the host"),
    ("connection closed", "the server closed the connection"),
)
ALIAS_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]*")
MAX_REMOTE_DEPTH = 32
MAX_REMOTE_NODES = 100000
MAX_REMOTE_ROWS = 5000
TOO_DEEP = "the server's answer is nested too deeply or has too many nodes"


def json_within_limits(
    value, max_depth: int = MAX_REMOTE_DEPTH, max_nodes: int = MAX_REMOTE_NODES
) -> bool:
    """True when a parsed JSON value is at most `max_depth` deep and has at most `max_nodes` nodes."""
    stack, nodes = [(value, 1)], 0
    while stack:
        item, depth = stack.pop()
        nodes += 1
        if nodes > max_nodes or depth > max_depth:
            return False
        if isinstance(item, dict):
            stack.extend((v, depth + 1) for v in item.values())
        elif isinstance(item, list):
            stack.extend((v, depth + 1) for v in item)
    return True


def remote_rows_valid(rows: list) -> bool:
    """Every row a reader will touch has the types it expects."""
    if len(rows) > MAX_REMOTE_ROWS:
        return False
    for row in rows:
        if not isinstance(row, dict):
            return False
        if not all(isinstance(row.get(key), str) for key in ("check", "status", "detail")):
            return False
        for key in ("state", "category", "tool", "reason", "version"):
            if row.get(key) is not None and not isinstance(row.get(key), str):
                return False
    return True


def fetch_remote(alias: str, runner: Callable = subprocess.run) -> dict:
    """The server's doctor document over the read-only key:  the forced command runs the doctor with
    --json whatever is asked, so nothing is sent.  Any failure is `reachable: false` with the reason."""
    if not ALIAS_RE.fullmatch(alias or ""):
        return unreachable_server(f"{NO_ROUTE} (the ssh alias is not a plain host alias)")
    try:
        config = runner(
            ["ssh", "-G", alias],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return unreachable_server(f"{NO_ROUTE} (ssh could not run:  {type(exc).__name__})")
    hostname = ""
    for line in (config.stdout or "").splitlines():
        if line.lower().startswith("hostname "):
            hostname = line.split(None, 1)[1].strip()
            break
    if config.returncode != 0 or not hostname or hostname.lower() == alias.lower():
        return unreachable_server(f"{NO_ROUTE} (the ssh alias {alias} is not configured)")
    try:
        out = runner(
            ["ssh", *SSH_OPTIONS, alias],
            capture_output=True,
            timeout=REMOTE_TIMEOUT,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return unreachable_server(f"ssh {alias} did not answer within {REMOTE_TIMEOUT} seconds")
    except (OSError, subprocess.SubprocessError) as exc:
        return unreachable_server(f"ssh {alias} could not run ({type(exc).__name__})")
    stdout = out.stdout or b""
    if isinstance(stdout, str):
        stdout = stdout.encode()
    # The doctor exits 1 when the server has a FAIL row;  that is still an answer.  255 is ssh's own.
    if out.returncode not in (0, 1):
        err = out.stderr or b""
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        err = err.lower()
        phrase = next((says for marker, says in SSH_ERRORS if marker in err), None)
        return unreachable_server(
            f"ssh {alias} exited {out.returncode}" + (f" ({phrase})" if phrase else "")
        )
    if len(stdout) > MAX_REMOTE_BYTES:
        return unreachable_server(f"the server's answer is larger than {MAX_REMOTE_BYTES} bytes")
    try:
        doc = json.loads(stdout.decode("utf-8", "replace"))
    except RecursionError:
        return unreachable_server(TOO_DEEP)
    except ValueError:
        return unreachable_server("the server answered with something that is not JSON")
    if not json_within_limits(doc):
        return unreachable_server(TOO_DEEP)
    if not isinstance(doc, dict) or not isinstance(doc.get("checks"), list):
        return unreachable_server("the server answered without a doctor document")
    if "schemaVersion" not in doc:
        return unreachable_server(
            "the server's doctor predates schemaVersion 1 (an old output shape)"
        )
    if doc.get("schemaVersion") != SCHEMA_VERSION:
        return unreachable_server(
            f"the server's doctor reports schemaVersion {doc.get('schemaVersion')!r}, not 1"
        )
    if doc.get("host") != "server":
        return unreachable_server(f"{alias} answered as host {doc.get('host')!r}, not the server")
    if not remote_rows_valid(doc["checks"]):
        return unreachable_server("the server's doctor answered with a malformed check row")
    doc["reachable"] = True
    doc["error"] = None
    return doc


def server_status_valid(status) -> bool:
    """A server status the Mac may keep:  a JSON object from fleet-server-status, within the
    size, depth and node bounds.  Anything else is dropped, never written."""
    if not isinstance(status, dict) or status.get("tool") != SERVER_STATUS_TOOL:
        return False
    # Half the node budget, so the doctor's own rows always fit beside it on the way to the Mac.
    if not json_within_limits(status, max_nodes=MAX_REMOTE_NODES // 2):
        return False
    try:
        # Measured as the doctor prints it, so the answer stays inside MAX_REMOTE_BYTES.
        size = len(json.dumps(status, indent=2).encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        return False
    return size <= MAX_SERVER_STATUS_BYTES


def read_server_status(path: Path | None = None) -> dict | None:
    """The collector's report on this host, or None when it is absent, too big or not one."""
    status = read_json_file(path or (HOME / SERVER_STATUS_RELATIVE), MAX_SERVER_STATUS_BYTES)
    return status if server_status_valid(status) else None


def keep_server_status(server: dict | None, path: Path | None = None) -> bool:
    """Take `serverStatus` out of the server's half and write it, when valid, 0600 and atomically
    to ~/.local/state/fleet-tools/server-status.json.  True when it was written.  A failed
    write leaves the previous file, which a reader ages out, and never fails the doctor."""
    if not isinstance(server, dict) or "serverStatus" not in server:
        return False
    status = server.pop("serverStatus")
    if not server.get("reachable") or not server_status_valid(status):
        return False
    try:
        write_report(path or (HOME / SERVER_STATUS_RELATIVE), status)
    except (OSError, ValueError):
        return False
    return True


def server_lanes_valid(lanes) -> bool:
    """A server lanes report the Mac may keep:  a JSON object from fleet-server-lanes,
    within size, depth and node bounds.  Anything else is dropped, never written."""
    if not isinstance(lanes, dict) or lanes.get("tool") != SERVER_LANES_TOOL:
        return False
    if lanes.get("schemaVersion") != 1:
        return False
    if not json_within_limits(lanes, max_nodes=MAX_REMOTE_NODES // 2):
        return False
    try:
        size = len(json.dumps(lanes, indent=2).encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        return False
    return size <= MAX_SERVER_LANES_BYTES


def read_server_lanes(path: Path | None = None) -> dict | None:
    """The server lanes report on this host, or None when absent, too big or invalid."""
    lanes = read_json_file(path or (HOME / SERVER_LANES_RELATIVE), MAX_SERVER_LANES_BYTES)
    return lanes if server_lanes_valid(lanes) else None


def keep_server_lanes(server: dict | None, path: Path | None = None) -> bool:
    """Take `serverLanes` out of the server's half and write it, when valid, 0600 and
    atomically to ~/.local/state/fleet-tools/server-lanes.json."""
    if not isinstance(server, dict) or "serverLanes" not in server:
        return False
    lanes = server.pop("serverLanes")
    if not server.get("reachable") or not server_lanes_valid(lanes):
        return False
    try:
        write_report(path or (HOME / SERVER_LANES_RELATIVE), lanes)
    except (OSError, ValueError):
        return False
    return True


def vm_status_valid(status) -> bool:
    """A VM status the Mac may keep:  a JSON object from fleet-vm-status at the schema
    version this doctor reads, within the depth and node bounds.  Anything else is
    refused, never written:  the previous report stays and its age speaks."""
    if not isinstance(status, dict):
        return False
    if (
        status.get("tool") != VM_STATUS_TOOL
        or status.get("schemaVersion") != VM_STATUS_SCHEMA_VERSION
    ):
        return False
    # Muster can only ever show a report whose generatedAt it can read (a timeless
    # one reads unknown forever), so keeping such an answer would overwrite the
    # last good file with one that can never be current.
    if parse_utc(status.get("generatedAt")) is None:
        return False
    return json_within_limits(status, max_nodes=MAX_REMOTE_NODES // 2)


def fetch_vm_status(
    target: str, runner: Callable = subprocess.run
) -> tuple[dict | None, str | None]:
    """One VM's report over its read-only key:  the forced command prints the collector's
    document whatever is asked, so nothing is sent.  (document, None) or (None, reason)."""
    try:
        out = runner(
            ["ssh", *SSH_OPTIONS, target],
            capture_output=True,
            timeout=VM_TIMEOUT,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return None, f"ssh {target} did not answer within {VM_TIMEOUT} seconds"
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"ssh {target} could not run ({type(exc).__name__})"
    stdout = out.stdout or b""
    if isinstance(stdout, str):
        stdout = stdout.encode()
    if out.returncode != 0:
        return None, f"ssh {target} exited {out.returncode}"
    if len(stdout) > MAX_VM_STATUS_BYTES:
        return None, f"the answer is larger than {MAX_VM_STATUS_BYTES} bytes"
    try:
        doc = json.loads(stdout.decode("utf-8", "replace"))
    except (RecursionError, ValueError):
        return None, "the answer is not JSON"
    if not vm_status_valid(doc):
        return None, "the answer is not a fleet-vm-status report this doctor reads"
    return doc, None


def pull_vms(
    config_path: Path | None = None,
    state_dir: Path | None = None,
    runner: Callable = subprocess.run,
) -> list[dict]:
    """Pull every configured VM's report to ~/.local/state/fleet-tools/vms/<label>.json.

    The config at ~/.config/fleet-tools/vm-hosts.json is `{"vms": [{"label", "destination",
    "user"?}]}`.  A missing config is the feature off:  no ssh runs and nothing is written.
    The label becomes a filename, so it is validated strictly before anything else.  A
    failed VM keeps its previous report and never fails the doctor or the other VMs."""
    config_path = config_path or (HOME / VM_HOSTS_RELATIVE)
    state_dir = state_dir or (HOME / VMS_RELATIVE)
    if not config_path.exists():
        return []
    try:
        config = json.loads(config_path.read_text())
        entries = config["vms"] if isinstance(config, dict) else None
        if not isinstance(entries, list):
            raise ValueError("no vms list")
    except (OSError, ValueError, KeyError) as exc:
        return [
            {
                "label": None,
                "ok": False,
                "error": f"{config_path} is not a readable vm-hosts config ({type(exc).__name__})",
            }
        ]
    results: list[dict | None] = [None] * len(entries)
    jobs: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        label = entry.get("label") if isinstance(entry, dict) else None
        destination = entry.get("destination") if isinstance(entry, dict) else None
        user = entry.get("user") if isinstance(entry, dict) else None
        if not isinstance(label, str) or not VM_LABEL_RE.fullmatch(label):
            results[index] = {
                "label": label,
                "ok": False,
                "error": "the label is not a plain filename-safe name",
            }
            continue
        if label in seen:
            results[index] = {
                "label": label,
                "ok": False,
                "error": "the label is already configured; the first entry wins",
            }
            continue
        seen.add(label)
        if not isinstance(destination, str) or not VM_HOST_RE.fullmatch(destination):
            results[index] = {
                "label": label,
                "ok": False,
                "error": "the destination is not a plain ssh alias or host",
            }
            continue
        if user is not None and (not isinstance(user, str) or not VM_USER_RE.fullmatch(user)):
            results[index] = {
                "label": label,
                "ok": False,
                "error": "the user is not a plain login name",
            }
            continue
        jobs.append((index, label, f"{user}@{destination}" if user else destination))
    if jobs:
        # Fetch in parallel:  the pull runs before the combined report is written, so a
        # serial 60 second timeout per hung VM would delay that report by N timeouts.
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(VM_PULL_WORKERS, len(jobs))
        ) as pool:
            fetched = list(pool.map(lambda job: fetch_vm_status(job[2], runner), jobs))
        for (index, label, _target), (doc, error) in zip(jobs, fetched):
            if doc is None:
                results[index] = {"label": label, "ok": False, "error": error}
                continue
            try:
                write_report(state_dir / f"{label}.json", doc)
            except (OSError, ValueError) as exc:
                results[index] = {
                    "label": label,
                    "ok": False,
                    "error": f"the report could not be written ({type(exc).__name__})",
                }
                continue
            results[index] = {"label": label, "ok": True, "error": None}
    return [result for result in results if result is not None]


def app_processes():
    """AFC-576:  scripts/fleet_app_processes.py beside this file, or None when it cannot load.
    Loaded by path, because `python3 -I` leaves this folder off sys.path."""
    try:
        import importlib.util

        path = Path(__file__).resolve().parent / "fleet_app_processes.py"
        spec = importlib.util.spec_from_file_location("fleet_app_processes", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception:
        return None


def combined_report(docs: list) -> dict:
    apply_skew(docs)
    return {
        "schemaVersion": REPORT_SCHEMA_VERSION,
        "tool": "fleet-tools-doctor",
        "generatedAt": utc_now(),
        "hosts": docs,
    }


def write_report(path: Path, report_doc: dict) -> None:
    """Atomic and private:  a 0600 temporary file in the same folder, fsynced, then renamed over.
    The folder must be a real directory, created 0700 when absent.  It is opened once with
    O_NOFOLLOW, and the temporary file, the rename and the folder fsync all go through that one
    descriptor, so a folder swapped for a symlink after the check cannot redirect the report
    (Kody, PR 1477).  A symlinked folder is refused with ValueError."""
    if path.parent.is_symlink():
        raise ValueError(f"refusing to write the report through a symlinked folder:  {path.parent}")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    dir_fd = open_report_folder(path.parent)
    try:
        tmp = f".report.{os.getpid()}.{secrets.token_hex(8)}.tmp"
        fd = os.open(
            tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd
        )
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as handle:
                json.dump(report_doc, handle, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=dir_fd)
            except OSError:
                pass
            raise
        # The rename has already replaced the report atomically;  syncing the folder makes that rename
        # survive a power cut, as the other collectors do.  A file system that does not support a folder
        # fsync says so with EINVAL or ENOTSUP, and only that answer is let through:  a lost rename then
        # leaves the previous report, which a reader ages out to unknown.  Any other failure is raised.
        try:
            os.fsync(dir_fd)
        except OSError as error:
            if error.errno not in FOLDER_FSYNC_UNSUPPORTED:
                raise
    finally:
        os.close(dir_fd)


def open_report_folder(folder: Path) -> int:
    """The report folder as a descriptor, refusing a symlink (ELOOP) or a non-folder (ENOTDIR) at the
    moment it is opened, not before."""
    try:
        return os.open(str(folder), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            raise ValueError(
                f"refusing to write the report through a symlinked folder:  {folder}"
            ) from error
        raise


# The errors a file system gives when it does not support fsync on a folder at all.
FOLDER_FSYNC_UNSUPPORTED = frozenset(
    getattr(errno, name) for name in ("EINVAL", "ENOTSUP", "EOPNOTSUPP") if hasattr(errno, name)
)


def state_counts(doc: dict) -> str:
    counts: dict = {}
    for row in doc.get("checks") or []:
        if isinstance(row, dict) and row.get("category") not in VERDICT_EXCLUDED:
            counts[row.get("state")] = counts.get(row.get("state"), 0) + 1
    order = ("current", "stale", "missing", "unknown", "absent")
    return ", ".join(f"{counts[s]} {s}" for s in order if counts.get(s)) or "no rows"


def stable_failing(line: str) -> str:
    """Dedup key for a failing line:  elapsed-minute counters tick every run."""
    return re.sub(r"\b\d+ minutes ago\b", "<N> minutes ago", line)


def posted_message_id(stdout: object) -> int | None:
    """The message id from `simple-chat post --json`, which prints one JSON object with an `id`.

    The object may be on one line among others, or pretty-printed over several lines, so each
    line is tried and then the whole output."""
    text = str(stdout or "")
    candidates = [line.strip() for line in text.splitlines() if line.strip().startswith("{")]
    candidates.append(text.strip())
    for candidate in candidates:
        try:
            doc = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(doc, dict):
            message_id = doc.get("id")
            if type(message_id) is int and message_id > 0:
                return message_id
    return None


# simple-chat exit codes (scripts/simple_tools/cli.py):  2 usage, 3 credential, realm or refusal,
# 5 Zulip answered with an error.  Those mean the edit was not applied.  6 is a network error that
# may have reached Zulip, and 1 an internal error, so neither proves the edit did not happen.
EDIT_REFUSED_CODES = frozenset({2, 3, 5})
# A proxy status in front of Zulip says nothing about whether the edit was stored.
GATEWAY_STATUS_RE = re.compile(r"\bHTTP 50[234]\b")


def edit_outcome(argv: list[str], runner: Callable) -> str:
    """Return "edited", "refused" (clearly not applied) or "unknown" (it may have been applied)."""
    try:
        result = runner(argv, capture_output=True, text=True, timeout=60, check=False)
    except OSError:  # simple-chat is missing from PATH:  nothing was sent
        return "refused"
    except subprocess.SubprocessError:  # timed out:  the edit may already be on Zulip
        return "unknown"
    if result.returncode == 0:
        return "edited"
    if result.returncode in EDIT_REFUSED_CODES and not GATEWAY_STATUS_RE.search(
        f"{result.stdout or ''}\n{result.stderr or ''}"
    ):
        return "refused"
    return "unknown"


def post_changes(report: Report, runner: Callable = subprocess.run) -> bool:
    """Report the failing set to Zulip without repeating a standing problem every run.

    A new message goes out on the first run and whenever the set of failing checks changes (a check
    fails or clears, including the all-clear), and its id is kept in STATE.  When the same checks
    still fail but a line's text changed (beyond the elapsed-minute counter), the kept message is
    edited instead, so the topic shows the current text without a new notification.  An edit Zulip
    refused falls back to a new post;  an edit that timed out or hit a network error may have been
    applied, so nothing is posted and the next run tries the edit again.  A new post that timed out or
    hit a network error may have landed too, so its set is remembered without an id:  the next run
    does not post the same text again, and a later change posts a new message.  A STATE with no
    message id (an older doctor) posts as before.  Two exceptions post a new tagged message even
    when the set of failing checks is unchanged:  a listener outage tags the owner once per
    outage, because the listener carries the wakes, and that tagged post is sent again on the
    next run when the previous tagged post may have been lost — the owner counts as told only
    when Zulip accepted the tagged post."""
    # Lifecycle findings are report-only. They never enter the ordinary alert state.
    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    previous = state.get("failing")
    previous = previous if isinstance(previous, list) else []
    previous_checks = state.get("checks")
    standing = previous_checks if isinstance(previous_checks, list) else []
    listener_was_down = LISTENER_CHECK in standing
    # Only a healthy reading ends these, so one unread run never posts the all-clear and then the
    # same failure again.
    held = [check for check in (LISTENER_CHECK, SENTRY_ALERTS_CHECK) if check in standing]
    rows = [
        r
        for r in report.rows
        if (r["status"] == "FAIL" and not is_lifecycle_row(r))
        or (r["check"] in held and r["status"] == "WARN")
    ]
    failing = sorted(f"{r['check']}: {r['detail']}" for r in rows)
    checks = sorted(str(r["check"]) for r in rows)
    # The listener is the one failure an agent cannot be woken for, because it carries the wakes.
    # So the owner is tagged once per outage, and counts as told only when Zulip took the tagged post.
    # A post that may have been lost is sent again:  a repeat is better than silence here.
    owner_told = listener_was_down and state.get("owner_told") is True
    tag_post = LISTENER_CHECK in checks and not owner_told
    message_id = state.get("message_id")
    if not (type(message_id) is int and message_id > 0):
        message_id = None
    unchanged = [stable_failing(f) for f in failing] == [stable_failing(str(p)) for p in previous]
    if unchanged and not tag_post:
        return False
    host = os.uname().nodename
    if failing:
        body = (
            f"fleet-tools-doctor on {host}:  {len(failing)} failing check{'s' if len(failing) != 1 else ''}.\n"
            + "\n".join(f"- {line}" for line in failing)
        )
        if LISTENER_CHECK in checks:
            body = f"{LISTENER_DOWN}\n{body}"
    else:
        body = f"fleet-tools-doctor on {host}:  every check passes again."
    # An edit leaves the kept message tagged or not, as it was.
    tag_kept = LISTENER_CHECK in checks and state.get("owner_tagged") is True

    def tagged(text: str, tag: bool) -> str:
        return f"{OWNER_MENTION} {text}" if tag else text

    def remember(kept_id: int | None, tag: bool = False, told: bool = owner_told) -> None:
        doc: dict = {"failing": failing, "checks": checks}
        if told and LISTENER_CHECK in checks:
            doc["owner_told"] = True
        if kept_id is not None:
            doc["message_id"] = kept_id
            if tag:
                doc["owner_tagged"] = True
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(doc))

    if failing and message_id is not None and previous_checks == checks and not tag_post:
        outcome = edit_outcome(
            [
                sys.executable,
                str(Path(__file__).with_name("service_zulip.py")),
                "--service",
                "doctor",
                "edit",
                "--id",
                str(message_id),
                tagged(body, tag_kept),
            ],
            runner,
        )
        if outcome == "edited":
            remember(message_id, tag_kept)
            return True
        if outcome == "unknown":
            # A timeout or network error may have applied the edit, and a new post on top of it
            # would repeat the same text in the topic.  Keep STATE as it is, so the next run edits
            # the same message again.
            return False
        # Zulip refused the edit (the message is gone or past its edit window) or simple-chat is
        # missing:  post a new message instead and keep its id.
    argv = [
        sys.executable,
        str(Path(__file__).with_name("service_zulip.py")),
        "--service",
        "doctor",
        "post",
        tagged(body, tag_post),
    ]
    try:
        result = runner(argv, capture_output=True, text=True, timeout=60, check=False)
    except (
        OSError
    ):  # simple-chat is missing from PATH:  nothing was sent, so the next run tries again
        return False
    except subprocess.SubprocessError:
        # Timed out:  the post may already be on Zulip.  Remember this set without an id, so the
        # next run does not post the same text again;  a later text change posts a new message.
        remember(None)
        return False
    if result.returncode == 0:
        remember(posted_message_id(result.stdout), tag_post, owner_told or tag_post)
        return True
    if result.returncode not in EDIT_REFUSED_CODES or GATEWAY_STATUS_RE.search(
        f"{result.stdout or ''}\n{result.stderr or ''}"
    ):
        # A network or internal error that may have reached Zulip:  the same rule as a timeout.
        remember(None)
    return False


def check_agent_config(report: Report, home: Path | None = None) -> None:
    """One row for agent-config drift on this host.

    The import stays inside the function.  A syntax or import failure in the
    reconciler must warn here and leave the rest of the doctor running: the
    Mac LaunchAgent still starts this file on Python 3.9.
    """
    root = Path(home) if home is not None else HOME
    try:
        scripts = Path(__file__).resolve().parent
        if str(scripts) not in sys.path:
            sys.path.insert(0, str(scripts))
        from fleet_agent_config.reconcile import check as agent_check

        env = os.environ.copy()
        env["HOME"] = str(root)
        result = agent_check(str(root), env=env)
    except Exception as exc:
        report.add(
            "agent-config",
            "WARN",
            "agent config check could not run (%s)" % type(exc).__name__,
            state="unknown",
            category="agent-config",
        )
        return
    blocking = [item for item in result.findings if item.status in ("drift", "refused", "error")]
    if blocking:
        shown = ", ".join("%s:%s" % (item.surface, item.name) for item in blocking[:8])
        report.add(
            "agent-config",
            "FAIL",
            "drift: " + shown,
            state="stale",
            category="agent-config",
        )
        return
    report.add(
        "agent-config",
        "OK",
        result.summary(),
        state="current",
        category="agent-config",
    )


def run(
    argv: list[str] | None = None,
    env: dict[str, str] | None = None,
    runner: Callable = subprocess.run,
    fetch: Callable = http_get,
) -> tuple[Report, int]:
    parser = argparse.ArgumentParser(
        prog="fleet-tools-doctor", description=__doc__.split("\n\n")[0]
    )
    parser.add_argument(
        "--seats", default="", help="comma-separated seats whose credentials this host must hold"
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--no-network",
        action="store_true",
        help="read nothing from GitHub, npm or brew:  fleet tool rows turn unknown, never current",
    )
    parser.add_argument(
        "--post",
        action="store_true",
        help="when the set of failing checks changes, post with the bound dedicated service identity to #Work-In-Progress, topic 'fleet tools doctor'; edit only that identity's own post when a failing line changes",
    )
    parser.add_argument(
        "--no-registry",
        action="store_true",
        help="skip the tool registry (no `<tool> --version` probes), for a caller with a short time budget",
    )
    parser.add_argument(
        "--remote",
        metavar="ALIAS",
        help="also read the server's doctor over this read-only ssh alias (fleet-tools-ro;  docs/protocols/fleet-tool-parity.md)",
    )
    parser.add_argument(
        "--vms",
        action="store_true",
        help="also pull each VM in ~/.config/fleet-tools/vm-hosts.json over its read-only forced-command key into ~/.local/state/fleet-tools/vms/<label>.json (0600, atomically; a missing config is a no-op, and a failed VM never fails the run)",
    )
    parser.add_argument(
        "--write",
        metavar="PATH",
        help="write the combined report (this host plus the server) to PATH, 0600 and atomically;  '-' prints it instead",
    )
    parser.add_argument(
        "--credential-lifecycle",
        action="store_true",
        help="show report-only credential lifecycle findings from a verified local metadata writer",
    )
    probe_modes = parser.add_mutually_exclusive_group()
    probe_modes.add_argument(
        "--probe-families",
        action="store_true",
        help="with --seats:  start each named seat's own route (its assigned hosted adapter, else the stdio server) and make one harmless read call per tool family as that seat (probe:<seat>:<family> is ok, policy, config or dispatch;  a credential gap or a broken route is red), and record whether tools/list returned zero tools (probe:<seat>:tools).  Live calls, so opt-in:  off, this run is unchanged",
    )
    probe_modes.add_argument(
        "--probe-enrolled",
        action="store_true",
        help="probe only seats enrolled for this doctor in Infisical through assigned hosted adapters",
    )
    parser.add_argument(
        "--listener-only",
        action="store_true",
        help="read only the Zulip listener (the 10-minute timer);  with --post, post through the same change posting, merged with the standing failing set",
    )
    args = parser.parse_args(argv)
    if args.listener_only:
        return run_listener_only(args, runner)
    if args.probe_families and not args.seats.strip():
        parser.error(
            "--probe-families needs --seats:  name the seats whose routes are to be probed"
        )
    if args.probe_enrolled and args.seats:
        parser.error("--seats is for manual checks; --probe-enrolled reads Infisical")
    report = Report()
    enrolled = read_probe_enrollment(report) if args.probe_enrolled else ()
    env = dict(os.environ if env is None else env)
    if args.probe_enrolled:
        env.pop(PROBE_ENROLLMENT_TOKEN, None)
    network = not args.no_network
    host = host_kind()
    report_path = Path(args.write).expanduser() if args.write and args.write != "-" else None
    previous = read_json_file(report_path or (HOME / REPORT_RELATIVE))
    expected = read_tip(network, runner)
    updater = None
    # The layout is what this host runs, decided by the host's own commands (OPS-1095):  a release checkout
    # left on the Mac is the server's layout and never makes the Mac server-style.
    on_mac_runtime = host_layout(host) == "managed"
    if on_mac_runtime:
        updater = check_mac_updater(report, runner, previous)
    if on_mac_runtime:
        # simple-chat, board and every Mac copy come from the managed runtime, so the Mac's rows are
        # always judged against it, even if an old release receipt is still on disk.
        rt = check_mac_runtime(report, runner, expected, updater, previous)
    else:
        rt = check_runtime(report, network, runner, expected, updater, previous)
    if on_mac_runtime and (RUNTIME / "repo/.git").exists():
        # A release checkout left on a Mac-style host:  the server's layout, retired here since 2026-10-19.
        # It does not change how this host is judged, but it is stale state on the disk.
        why = (
            f"a fleet-cli release checkout sits at {RUNTIME / 'repo'};  this Mac runs the managed runtime, "
            "so the checkout is unused"
        )
        report.add(
            "runtime-layout:release-checkout",
            "WARN",
            why,
            state="unknown",
            category="fleet-tool",
            reason=why,
        )
    checkouts = check_checkouts(report, network, runner, host)
    if host == "mac":
        check_app_deployments(report, network, runner, previous)
    check_commands(report)
    check_catalogs(report, host)
    check_tool_files(report)
    check_fleet_mode_doc(report, rt)
    if host == "mac":
        # The installed copies are the Mac's own state and are checked on every Mac, whichever
        # runtime layout it has:  they are not part of the layout choice.
        check_mac_copies(report, runner=runner, tip=(expected or {}).get("rev"))
    if on_mac_runtime:
        check_mac_tools(report, rt, runner)
        check_placement_watch(report)
    elif host == "server" and (RUNTIME / "repo/.git").exists():
        check_server_timers(report, runner)
        check_server_status_timer(report)
        check_server_tools(report, rt, checkouts, runner)
        check_placement_watch(report)
    if not args.no_registry:
        check_registry(report, host, network, runner, fetch)
    seats = [s.strip().upper() for s in args.seats.split(",") if s.strip()]
    judged = list(dict.fromkeys(seats + ["CODEX", "CLAUDE"]))
    fleetlink_names = infisical_names("/fleetlink", env, "ai-fleet-coordinator")
    fleetlink_tokens = {
        seat: seat_has_fleetlink_token(seat, env, fleetlink_names) for seat in judged
    }
    for seat in seats:
        check_seat(report, seat, env, fleetlink_tokens[seat])
        check_mcp_startup(report, seat)
    if args.probe_families:
        check_families(report, seats, runner)
    elif enrolled:
        check_families(
            report,
            enrolled,
            runner,
            assigned_only=True,
            timeout=scheduled_probe_timeout(len(enrolled)),
        )
    check_mcp(
        report,
        {seat: fleetlink_tokens[seat] for seat in ("CODEX", "CLAUDE")},
    )
    check_listener(report, host, runner, confirm=args.post)
    check_sentry_alerts(report, host, env, network=network)
    check_credential_renewal(report, host)
    check_wake_router(report, host)
    check_notes(report, host, env, runner, network=network)
    check_agent_config(report)
    if args.credential_lifecycle and host in LIFECYCLE_PATHS:
        check_credential_lifecycle(report, host, LIFECYCLE_PATHS[host])
    if host == "server" and args.probe_enrolled and args.post:
        keep_scheduled_probe_snapshot(report)
    elif host == "server" and args.json and not (args.probe_enrolled or args.probe_families):
        read_scheduled_probe_snapshot(report)
    if args.post:
        escalate_unknown(report)
    finalize_rows(report, host)
    doc = host_document(report, host, expected, network, updater)
    if args.post:
        with state_lock():
            post_changes(report, runner)
        post_notices(report, runner)
    server = None
    if args.remote:
        server = fetch_remote(args.remote, runner)
        # The server's status report rides in its doctor document;  it never enters the combined
        # report, and only the Mac, writing a report file, keeps a copy.
        if host == "mac" and report_path:
            keep_server_status(server)
            keep_server_lanes(server)
        else:
            server.pop("serverStatus", None)
            server.pop("serverLanes", None)
    elif host == "mac" and args.write:
        server = unreachable_server(f"{NO_ROUTE} (no --remote given)")
    vms = pull_vms(runner=runner) if args.vms else []
    scan = app_processes()  # AFC-576:  the fleet-app process scan
    if scan and host == "mac" and report_path:
        mac_scan = scan.scan_host("mac", runner=runner, home=HOME)
        scan.keep(server, mac_scan, report_path.parent / scan.REPORT_NAME, write_report)
    elif server is not None:
        server.pop("appProcesses", None)
    combined = None
    if args.write:
        docs = json.loads(
            json.dumps([dict(doc, reachable=True, error=None)] + ([server] if server else []))
        )
        combined = combined_report(docs)
        if report_path:
            write_report(report_path, combined)
    if args.write == "-":
        print(json.dumps(combined, indent=2))
    elif args.json:
        if host == "server":
            status = read_server_status()
            if status is not None:
                doc["serverStatus"] = status
            lanes = read_server_lanes()
            if lanes is not None:
                doc["serverLanes"] = lanes
            if scan:
                doc["appProcesses"] = scan.scan_host("server", runner=runner, home=HOME)
        print(json.dumps(doc, indent=2))
    elif report_path:
        far = ""
        if server is not None:
            far = ";  server " + (
                state_counts(server)
                if server.get("reachable")
                else f"unreachable:  {server.get('error')}"
            )
        print(f"fleet-tools-doctor:  wrote {report_path}:  {host} {state_counts(doc)}{far}")
        for vm in vms:
            line = (
                f"vm {vm['label']}:  pulled"
                if vm["ok"]
                else f"vm {vm['label']}:  not pulled ({vm['error']})"
            )
            print(f"fleet-tools-doctor:  {line}")
    else:
        for row in report.rows:
            print(f"{row['status']:<4}  {row['check']:<28} {row['detail']}")
        if server is not None:
            if server.get("reachable"):
                print(f"-- server ({server.get('hostname')}):")
                for row in server.get("checks") or []:
                    print(
                        f"{row.get('status', ''):<4}  {row.get('check', ''):<28} {row.get('detail', '')}"
                    )
            else:
                print(f"-- server unreachable:  {server.get('error')}")
        for vm in vms:
            print(
                f"-- vm {vm['label']}:  {'pulled' if vm['ok'] else 'not pulled (' + str(vm['error']) + ')'}"
            )
    return report, 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
