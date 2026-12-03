# Server Codex Lane Guard

Installed 2026-10-19 for the owner's authorized server lane-protection task.
This is an on-demand native tool hook, not a background job or launcher wrapper.

The hook is registered in `/home/jay/.codex/hooks.json` and runs
`/usr/bin/python3 -I -S /home/jay/.codex/hooks/server-lane-guard/guard.py`.
Isolated Python startup avoids inherited Python paths and site instrumentation.
Codex 0.160.0's native app-server `hooks/list` reports this hook enabled and
trusted from both integration and lane directories.  Only this new hook's
exact native `currentHash` was trusted using `config/value/write`; existing
approval, sandbox, project trust, MCP, plugin and feature settings were preserved.
No global trust bypass or managed policy was enabled.

## Behavior

- `/home/jay/Code` holds GitHub integration copies.  Direct edits, commits, checkouts,
  opaque scripts and builds there are refused.
- Read-only listing, search, `git status`, log, diff and worktree listing remain
  available.  Git fetch and explicit fast-forward-only origin/main updates are
  allowed.  Existing remote configuration and standard Git behavior still apply.
- New worktrees must target `/home/jay/apps/lanes`.  New branches use the current
  seat's registered prefix; launcher seat variables and existing AGENT_SEAT are
  preserved, and no identity or fleet authorization is granted by the hook.
- Absolute integration paths are checked even from a lane.  Path checks resolve
  symlinks.  Patch additions, updates, deletes and moves are checked; direct
  Edit/Write path inputs are also checked.
- The existing fleet parser additionally refuses recognizable fleet clones,
  worktrees and archive checkouts into temporary directories.

Native Codex 0.160 normalizes a unified-exec call's hook input to
`tool_input.command`, omitting the actual per-call `workdir`.  The session's
`cwd` alone therefore cannot establish where a relative shell write will run.
To close that accidental-write gap, opaque or mutating shell calls require an
explicit absolute directory and a success-gated command:

```sh
cd /home/jay/apps/lanes/Congress.Trade/codex-example/app && npm test
```

Use the actual lane and application subdirectory.  A `workdir` tool argument
alone is insufficient.  An explicit absolute directory outside `/home/jay/Code`
can also be used for authorized server configuration or scratch work.  Relative
cd, a semicolon after cd, pipelines or backgrounding are handled conservatively.

## Verification

### Approved Docs Exception — October 30, 2026

The owner approved writes to `/mnt/fleet-extra/Code/Docs` only.  The installed guard permits structured document edits, contained directory creation and the named document collector from an owned lane with that exact output root.  All sibling Git integration checkouts remain protected.  Symlink escapes through the canonical path or known Code aliases, Git metadata, nested checkouts and mixed integration mutations remain denied.  Hook registration, configuration and trust settings were preserved byte for byte.

The original guard is backed up as `guard.py.before-docs-2026-10-30`.  Run `/usr/bin/python3 -I -S /home/jay/.codex/hooks/server-lane-guard/test_docs_guard.py -v` for the eight fake-path Docs regression cases, alongside the ten existing baseline cases below.  Neither suite writes to live integration checkouts.

Run these on demand; they install no listener or persistent process:

```sh
/usr/bin/python3 -I -S /home/jay/.codex/hooks/server-lane-guard/test_guard.py -v
/usr/bin/python3 -I -S /home/jay/.codex/hooks/server-lane-guard/native_hooks.py
/usr/bin/python3 -I -S /home/jay/.codex/hooks/server-lane-guard/native_smoke.py
```

The ten regression groups cover read-only and integration maintenance commands,
compound shell calls, hidden workdir ambiguity, direct and patch edits, absolute
targets, symlinks, lane worktrees and fleet temp checkouts.

The native smoke test starts a temporary stdio app-server and a loopback-only
synthetic Responses provider.  MCP connections and plugins are disabled only
for that test process; no external model or fleet request is made.  It verifies
native `hook/completed` events: absolute and relative integration shell writes
and an integration patch are `blocked`; an explicitly located lane write and
integration `git status` are `completed`.  Only unique probe files are used,
and they are removed in `finally`.  No tracked repository files are changed.
The ephemeral test thread does not persist a live session mirror.

Native verification used the same user configuration and exact persisted hook
trust, without `--dangerously-bypass-hook-trust`.  The test injects synthetic
tool calls directly into the native router; it disables code-mode exposure for
its synthetic transport.  Code-mode nested-tool coverage is documented by
OpenAI but was not separately exercised by that transport.

## Activation And Limits

Start a new server Codex session or reconnect the Desktop remote session to load
the hook.  Existing servers/sessions were not stopped or restarted during the
task, so their hot reload is unverified.  `/hooks` can show the enabled/trusted
entry.  Server-side app-server enforcement was tested; the Mac Desktop UI was
not driven in this Linux task.

This is a conservative native tool guardrail, not filesystem isolation.  It
cannot prove the behavior of arbitrary scripts, indirect/encoded paths,
custom MCP file writers, already-running interactive shells or specialized
tool routes that opt out of hooks.  `write_stdin` does not re-run PreToolUse.
Codex may continue after hook errors/timeouts; no sandbox or approval settings
were changed to compensate.  Untrusted or modified hooks are skipped by Codex
until their exact definitions are trusted.  Review changes to this local code
before reusing the same trusted command definition.

Official contract: <https://developers.openai.com/codex/hooks>.

## Backups And Source

Original configuration and global instructions are preserved in
`/home/jay/.codex/backups/server-lane-guard-20261019T165215Z/`:

- `config.toml` contains the original bytes and is mode 600.  Do not print it;
  it contains MCP configuration with a credential.
- `AGENTS.md` contains the original instructions before the dated marker.
- `manifest.json` records the original config digest and that hooks.json was
  absent before installation.

The original config's non-hook parsed content was compared with the final
config and is identical.  The original AGENTS.md bytes remain an exact prefix
of the final file.  To roll back, remove only this hook registration and its
matching hooks.state entry, then remove the dated AGENTS.md marker; preserve
any later independent edits.  Do not blindly restore a now-stale full backup.

`vendor/fleet_lanes/{guard,layout}.py` and `fleet-apps.json` are local snapshots
of `/home/jay/.local/share/fleet-cli/current`, read before use.  Only the existing
fleet temp-checkout parser is reused; the integration-tree checks above are
new and scoped to this server.
