# AWS Z Code Host (AFC-1068)

Z Code on the AWS Windows host is an ordinary ZC seat whose chats carry the `A` host suffix: `MM.2.A: Title` is the second MM generation of the ZC seat on AWS.  The Operator chooses the pair and the generation across all hosts, and a resumed chat keeps its assignment.  The adapter is `scripts/simple_tools/platform_letter_zcode.py`; the shared client, its SSH transport and the Windows installer come from the AWS Codex host (AFC-1067, PR #3233 and its follow-up).

## What Is Different On This Host

- The session store is `%USERPROFILE%\.zcode\cli\db\db.sqlite`: on Windows the adapter takes the profile folder as the app's home, never a `HOME` some POSIX layer set.
- The hook reaches the registry through `--registry-ssh`: one bounded, scanned request on standard input to the server's own client.  No seat credential and no registry secret is on the host.
- A rename counts only when a reader of its own finds the new title in the store after the write.  The write and that read share one deadline of eight seconds, so a busy store cannot spend more of the hook's budget than the installer reserves.
- The session id is read under either spelling the app sends, `session_id` or `sessionId`.
- An install turns on `hooks.enabled` when the file does not name it, in the same write as the entries: Z Code keeps config-file hooks off until it is true and its default is off.
- An install refuses (`switch_unnamed_with_other_hooks`) and changes nothing when that file already holds another tool's hook: the switch stays off and that hook keeps its state.
- There is no wake receiver: the fleet cannot wake a chat there, and a chat reads its topics itself.

## Installation

Use the same reviewed revision as the managed server command, the staged client in its private path under the profile folder, and the installed Python 3.11 or later.  Confirm first that the managed server command supports `platform-letter registry-stdin`.  Run from the client root, substituting the existing outbound destination for `USER@SERVER`:

```powershell
python -I -B -Xutf8 scripts/platform-letter install --platform zcode --location aws --registry-ssh USER@SERVER
python -I -B -Xutf8 scripts/platform-letter install --platform zcode --check
```

The installer adds the `SessionStart`, `UserPromptSubmit` and `Stop` entries to `%USERPROFILE%\.zcode\cli\config.json`, backs the file up first, gives each entry at least 25 seconds on Windows, and leaves every other key as it found it, the MCP entries included.  A file that does not name `hooks.enabled` gets it set to true in that same write; a value that is there is never changed, a person's `false` included, and unrelated disabled hooks are preserved.  When that file already holds a hook that is not this platform's, the install refuses with `switch_unnamed_with_other_hooks` and writes nothing, because turning the switch on would start a hook nobody asked for.  Z Code runs the hooks a config file lists and starts command hooks through `cmd.exe`, so the app has no trust step of its own; permanent entries on the real profile still wait for the owner's approval, as the Codex entries do.

The rules file is the same composed source as on every host, with its own section for this one: `python3 -m fleet_lanes.install_rules plan zcode --home <home>` renders it in a lane, and on the host it is `%USERPROFILE%\.zcode\AGENTS.md`.

## Verification

1. `--check` exits 0, reports `enabled` as true, and reports `registry` as `{"configured": true, "transport": "ssh", "verified": false}`: the transport it was given, never a verified registry.
2. A chat started or resumed in a temporary profile gets a title of the form `XX.N.A: Words` in the store, found again by a reader of its own.
3. The actual registration is read over SSH with `platform-letter registry show --platform zcode --location aws --session-id NATIVE_ID` on the server.
4. The entries come out with `python -I -B -Xutf8 scripts/platform-letter install --platform zcode --remove`; the native thread data and the registry history stay.  A removal leaves `hooks.enabled` exactly as it found it, because the installer cannot tell whose preference an explicit value is.

## Tests

```sh
cd scripts
python3 -B -m unittest simple_tools.tests.test_platform_letter_zcode simple_tools.tests.test_platform_letter
```

A Windows host is shaped by its environment in the tests (`OS=Windows_NT`, `USERPROFILE`), so they run on any test host.  Every registry handle a test opens is closed before its temporary folder goes, so the suite also cleans up on Windows, where an open file cannot be removed.

The rules source is one of the files the installer renders, and the seeded manifest `fleet-seats.json` records the hash of the block it writes, so a change to `scripts/fleet_lanes/rules/seat-identity.zcode.md` goes stale there until the manifest is reseeded from `scripts/`:  `python3 -m fleet_config.seed_manifest` writes it, `python3 -m fleet_config.seed_manifest --check` confirms it, and `fleet_config.tests.test_manifest` and `fleet_config.tests.test_compliance` fail until then.
