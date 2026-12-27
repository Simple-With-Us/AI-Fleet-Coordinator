# Fleet tools on the server, from git

Since 2026-10-19 the Hetzner server runs `simple-chat`, `simple-board`, `recall`, `lane` and `fleet-mode` straight from a git checkout of AI-Fleet-Coordinator main.  Git is the history, so no release copies are stored.  This replaces the Mac-pushed releases in `coolify-fleet-cli-sync.md` (owner 2026-10-19: "use git for everything").

## Layout

- `~/.local/share/fleet-cli/repo` is a clone of AFC, checked out detached at the live commit.  Nothing else edits it.
- `~/.local/share/fleet-cli/current` is a symlink to `repo`.  The wrappers in `~/.local/bin` resolve `current` and exec the script inside it, so they did not change.
- `~/.local/share/fleet-cli/git-state.json` holds the live commit, the previous good one, and any commit skipped after a failed smoke test.
- `~/.local/share/fleet-cli/paused` keeps the old receiver from repointing `current` if a Mac push ever arrives.

## How an update happens

1. A merge to main that touches the tools runs `.github/workflows/fleet-cli-server-update.yml`.  It SSHes to the server with a key whose `authorized_keys` entry is `restrict` plus a forced command that only starts `fleet-cli-git-update.service`.  The key can do nothing else.
2. The service runs `scripts/fleet-cli-git-update.py update --home <account-home>` (the script accepts `--home`;  the unit also sets `Environment=HOME=` to that same home).  It fetches main, checks the new commit out, and runs the smoke test (every tool starts with an empty HOME).  A failure returns to the last good commit and skips the bad one until main moves again.  Any wrapper the host lacks is written;  existing ones are never touched.
3. `fleet-cli-git-update.timer` runs the same service hourly, in case a signal is lost.

The workflow runs only when the repository variable `FLEET_CLI_SIGNAL_ENABLED` is `true`.  It reads three repository secrets, which Infisical (AFC `prod` `/fleet-cli`) holds as the source of truth: `FLEET_CLI_UPDATE_SSH_KEY`, `FLEET_CLI_UPDATE_HOST` and `FLEET_CLI_UPDATE_KNOWN_HOSTS`.

### Automatic Recovery And Verification

The wrappers run through `current`.  If that link is missing after setup, the next update can reconnect it even when main has not moved.  Recovery requires the old receiver’s pause file, a prior validation record and a clean tracked checkout.  A failed or previously skipped candidate keeps the last validated commit connected.  Even if a fetch or checkout fails, the updater reconnects a still-validated checkout and reports the original error.  A completed update reports `current_restored: true` only when it creates the link.  It preserves local edits and refuses an unexpected destination, including a dangling link.

The server doctor checks that the link resolves to the checkout, its tracked files are clean, and the updater’s validated commit matches both the active checkout and the main revision read from GitHub.  A checkout interrupted before its smoke test completed cannot pass just because its commit matches main.

The doctor reads GitHub before taking a shared lock on the updater’s existing `update.lock`.  It reports the runtime as unknown when the updater is active or the lock cannot be read safely.

## Linux Secret Bootstrap (AFC-427)

Code installation does not provision authentication.  There is no shared reader any more:  the retired reader package and its Linux entrypoint are gone, so each consumer on the server holds its own scoped read-only service token in its own store (a 0600 file inside a 0700 directory) and reads through `scripts/fleet_infisical.py`.  It is an on-demand step; no service or session restart is needed.

Provide the consumer's own scoped read-only service token in the trusted process environment, and nothing else.  The shared client at `scripts/fleet_infisical.py` reads that grant by its own account name through `token_from_store`, and a missing or refused grant fails closed with the reason it could not be read (`no-token`, `token-unreadable`, `keychain-unavailable`).  No credential value or masked preview appears in diagnostics.  There is no machine identity here: the retired universal-auth pair is refused, and the shared client strips those variable names from a helper's environment instead of using them.  Infisical remains the source of application secrets, and every grant is minted, scoped and rotated in its own right.

The generated wrappers for `simple-chat`, `simple-board`, `recall`, and the CODEX stdio MCP exec with their inherited environment (`wrapper()` in `scripts/fleet-cli-release.py` does not load this entry point or inject a token), so provision approved authentication in that environment.  A direct Infisical consumer such as fleet knobs reads through the shared client with its own scoped token; a consumer that requires a token must receive one through its approved launcher.  Token injection by separately installed server wrappers is unverified here; a code update alone does not establish it.

Verify `simple-chat --as CODEX whoami` and `simple-board whoami` with the seat's bearer locator bound.  Linear should identify the Codex app.  A server needs no write switch: the bearer-verified seat is the write gate.  App Store Connect's existing client reads `ASC_KEY_ID`, `ASC_ISSUER_ID`, and `ASC_KEY_P8` from Fleet-OPS prod `/asc`; a read of `/v1/apps?limit=1` verifies authentication without registering or releasing an app.

## Server Commands

```bash
python3 -I ~/.local/share/fleet-cli/repo/scripts/fleet-cli-git-update.py status
systemctl start fleet-cli-git-update        # update now
python3 -I ~/.local/share/fleet-cli/repo/scripts/fleet-cli-git-update.py rollback
journalctl -u fleet-cli-git-update -n 20
```

`rollback` returns to the previous good commit and skips the current one until main moves.  `python3 scripts/fleet-tools-doctor.py --seats CLAUDE,CODEX` reports the checkout against origin/main.

## Install (once)

Run the setup as the account that owns the checkout:  the updater moves
`$HOME/.local/share/fleet-cli/repo` and writes wrappers into `$HOME/.local/bin`, so the service has to
run as that same account.  The unit says so, and the paths in `ExecStart` name that home outright, so a
checkout is never moved by a different account than the one that owns it, and a root-run unit cannot
rewrite the fleet's own tools.  The paths are spelled out instead of using the `%h` specifier, because `%h`
expands to the root account's home on the server's systemd even when the unit sets a user, which
would point the updater at the wrong tree.  Run the `install` step as root, because the unit files land in `/etc/systemd/system/`.

```bash
sudo -u <account> python3 -I scripts/fleet-cli-git-update.py setup
sudo install -m 644 scripts/systemd/fleet-cli-git-update.service scripts/systemd/fleet-cli-git-update.timer scripts/systemd/fleet-tools-doctor.service scripts/systemd/fleet-tools-doctor.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now fleet-cli-git-update.timer fleet-tools-doctor.timer
```

Then add the signal key to `/root/.ssh/authorized_keys` as `restrict,command="/usr/bin/systemctl start --no-block fleet-cli-git-update.service" ssh-ed25519 ...`.

## Instruction files (2026-11-29)

The Fleet Tools section of `~/.claude/CLAUDE.md` and `~/AGENTS.md` is tracked in `scripts/fleet-instructions/fleet-tools-section.md` (owner:  "AFC", iMessages 2026-11-29).  The server updater keeps it between `fleet-tools-section:begin` and `:end` marker lines in both files (CLAUDE.md is created when missing;  AGENTS.md only when the host has one), on every `setup` and `update`, so a merge to main deploys it.  Text outside the markers is never touched.  The file is backed up to `~/.local/share/fleet-cli/instruction-backups/` before each change, `rollback` restores the files and keeps the block off until the section text changes, and the update JSON carries `instructions_written` or `instructions_restored` as the receipt.  The write scope is these two files and that backup directory, nothing else.

On the Mac the same block is kept by the `fleet-instructions` unit in `deploy/mac/installs.toml` (`scripts/mac-deploy.py`, run from the 120-second runtime sync), which calls `fleet-cli-git-update.py instructions --repo $REPO`: backup of both files first, restore on a failed smoke (`instructions --check`), receipt in `~/.fleet-deploy/state.json`.  `instructions --rollback` restores the files and keeps the block off until the section text changes.
