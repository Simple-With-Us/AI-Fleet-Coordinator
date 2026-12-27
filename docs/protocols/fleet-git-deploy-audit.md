# Fleet files: git-tracked and auto-deployed (audit, 2026-11-29)

Rule (owner, 2026-11-29 4:17 AM CST): a GitHub merge updates the server and the Mac by itself.  Muster is a last resort, used only when no other mechanism can do it, and nothing here needs Muster open for a GitHub update to land.

Mechanisms, in the order to prefer:

1. **Mac runtime-sync** (launchd `com.jay.simple-tools-runtime-sync`, every 120 s).  Copies tracked files from the runtime checkout to their Mac paths per `deploy/mac/installs.toml`.
2. **Server git update** (`fleet-cli-git-update.service`, signalled by `.github/workflows/fleet-cli-server-update.yml` on merge, plus an hourly timer).  Checks out main, smoke-tests, rolls back on failure.  See `docs/protocols/fleet-cli-from-git.md`.
3. **Worker deploy** (`.github/workflows/worker-deploy.yml`: push to main, cron :11/:41, manual).  At most one deploy per 3600 s; a superseded run skips.  The live version is shown by the Cloudflare tag, not by a green run.
4. **Muster**, only for what 1 to 3 cannot do (rows marked Muster below).

## What is git-deployed today

| Aspect | Tracked source | Mac | Server | Mechanism |
|---|---|---|---|---|
| Fleet Tools section of `~/.claude/CLAUDE.md` and `~/AGENTS.md` | `scripts/fleet-instructions/fleet-tools-section.md` (#2678) | yes, applied between markers within about a minute of merge (checked 2026-11-29) | `~/.claude/CLAUDE.md` yes; `~/AGENTS.md` only if the host has one (it has none) | runtime-sync unit `fleet-instructions`; server updater |
| fleet CLIs (`simple-chat`, `simple-board`, `recall`, `lane`, `fleet-mode`) | `scripts/` | yes, units `fleet-rag`, `fleet-mode` | yes, git checkout of main | runtime-sync; server updater |
| `fleet-bearer-status.py`, the runtime-sync script itself | `scripts/` | yes | n/a | runtime-sync |
| The assigned hosted stdio transport every seat's launcher execs (`~/.local/libexec/assigned-hosted-stdio.py`) | `scripts/mcp-servers/assigned-hosted-stdio.py` | yes, unit `assigned-hosted-stdio` (AFC-1127): an exact file map, compared with the checkout on every tick, backed up and loaded as its smoke with no bearer | n/a | runtime-sync |
| simple-tools-mcp Worker code | `scripts/simple-tools-mcp/` | n/a | n/a (Cloudflare) | Worker deploy on merge |

## Not covered by the section markers (still hand-edited)

- The relay (`git-relay/`).  Every relay deploy is an owner-executed, transactional gate (`git-relay/deploy/*/README.md`: merging activates nothing).  A merge does not update it.  A separate hourly watch compares the live files with main and reports drift; it does not deploy.
- The per-seat stdio launchers in `~/.local/libexec` (`<seat>-simple-tools`), which exec the shared transport that the `assigned-hosted-stdio` unit keeps on main: the hand-made ones predate `scripts/simple_tools/stdio_launcher/launcher.py` and run the transport under another interpreter, so replacing them changes a seat's tool route and waits on that decision (AFC-1127).
- The rest of `~/AGENTS.md` and `~/.claude/CLAUDE.md` outside the managed block.  Next step: move more of the body under tracked sections, one section per PR.
- `com.jay.*` LaunchAgent plists not listed in `deploy/mac/manifest.toml`.  Several are excluded on purpose (operator, wake alerter, Muster services).
- Infisical secret values and Worker bindings.  These are secrets, so they are set by the owner or a scoped secret write, never from git.  Names and folders are tracked in docs only.
- Linear app registrations, app ids and OAuth installs.  Created in Linear's UI, so they cannot be deployed from git.
- Cloudflare account settings (Access, routes) outside the mapped Workers.

## Muster-only exceptions (for the owner to rule on)

None found where a git path is impossible.  Rows above that need an owner action (secrets, Linear apps) are not Muster either.  To confirm per item before the Fleet GitOps project lists them.

## Verification

Checked read-only on 2026-11-29: Mac files carried the #2678 block within one minute of the merge; the server checkout and `git-state.json` were at the current main commit with no bad commit recorded.
