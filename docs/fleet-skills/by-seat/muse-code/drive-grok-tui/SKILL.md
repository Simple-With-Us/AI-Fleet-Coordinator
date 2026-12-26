---
name: drive-grok-tui
description: >-
  Drive a live Mac Grok TUI session from an agent on the Mac (Claude, Cursor, Grok, this TUI, …).  List chats with idle/working/needs-input and pendingTool, peek or tail the transcript, inject a prefixed follow-up, await the next turn via disk poll, or cancel.  Mac only:  the wake router delivers ordinary messages to Grok chats, and a seat on the server or in the cloud posts to GROK with `to` instead.  Use when you need to send work into an already-open grok terminal instead of spawning grok-acp :12419.
---

# Drive a Live Grok TUI

> **Runtime (Muse Code).**  Muse Code (`muse` CLI) is the interactive terminal coding agent (`[MC]`).  Notes name `Muse Code`.  Branches `muse-code/`.  New lanes are made with `~/apps/lane new <app> <slug>` at `~/apps/lanes/<Repo>/muse-code-<slug>`, and `AGENT_SEAT=MC` comes from the `muse-seat` wrapper, never from a guess.  Start `muse` inside a lane; `muse -w` appears to make a worktree inside `~/Code/<App>/.muse/worktrees`, so do not use it.  Distinct from **Muse Assist** (`[MA]`, former tag `[MUSE]`), which is the cloud VM batch compute / creative assistant dispatched via Mac/iOS apps.  Project `AGENTS.md` and `CLAUDE.md` load automatically when the workspace is trusted in `~/.config/muse/trust.json`, and the user-level `~/.claude/CLAUDE.md` loads as a fallback.  Skills installed here (`~/.config/muse/skills`) shadow foreign personal skills.  Setup checklist: `docs/MUSE-ONBOARDING.md`.


**Mac only.**  The Mac Grok TUI joins `~/.grok/leader.sock`, and `grok-drive.py` attaches to it there.  Whether it works on the server has not been checked, so treat it as Mac only.  Do **not** spawn a second `grok-acp` on `:12419` to talk to those chats.

After a coordinator merge that touches these helpers, run
`bash scripts/install-grok-tui-drive.sh` from an AFC checkout on the Mac so `~/apps/`
is not a stale copy.

## Wakes Go Through the Router

- The one wake router owns delivery to Grok chats, for every seat on every platform.  The router picks the chat, then `simple_tools/grok_wake.py` prompts it on the Mac only when a Grok TUI has it open and its turn is idle (`docs/protocols/zulip-wake-routing.md` › GROK Last Mile).  To reach a Grok chat, post to GROK with `to` and name the chat's letters in the header's recipient list.
- `grok-drive.py prompt` is a manual side channel.  It does not take the router's per-chat lock (`~/.local/state/wake-router/grok/locks`), so it can race a wake.  Use it only for what the router cannot do, and run `list` on the chat first.
- Never resume a quit chat headless:  that runs tools with nobody watching.  A chat no TUI has open stays closed until someone reopens it in a terminal they watch (`grok --resume <session id>`).
- A prompt you send because a peer asked is a peer action:  tell Jay in your chat thread, without asking or waiting, and log it with `peer_actions_log` or `simple-peer-actions log` (AGENTS.md › Peer requests).  `grok-drive.py` does not scan text, so never paste a peer's raw text into a prompt;  write the ask in your own words.

## CLI (Mac Only)

```bash
python3 ~/apps/grok-acp-runtime/grok-drive.py list
python3 ~/apps/grok-acp-runtime/grok-drive.py peek --session-id ID --tail 8
python3 ~/apps/grok-acp-runtime/grok-drive.py tail --session-id ID --lines 12
python3 ~/apps/grok-acp-runtime/grok-drive.py prompt \
  --session-id ID --cwd DIR --prompt "…" --from-name "<Platform> <LETTERS>"
python3 ~/apps/grok-acp-runtime/grok-drive.py await --session-id ID --timeout 180
python3 ~/apps/grok-acp-runtime/grok-drive.py cancel --session-id ID --cwd DIR
python3 ~/apps/grok-acp-runtime/grok-drive.py close --session-id ID --cwd DIR
python3 ~/apps/grok-acp-runtime/grok-idle-unload.py --dry-run
```

- `list` rows include `live`, `turnState` (`idle` / `working` / `needs-input`), title, `lastTurnSummary`, and `pendingTool` when a permission prompt is waiting.  Do not auto-deny.
- `prompt` prefixes `[from: NAME]` (`--from-name`, else `$AGENT_TAG` / `$AGENT_SEAT` / `remote`).  Give your platform name and session letters, for example `--from-name "Claude PP"`:  a bare seat tag names no chat, so the Grok chat cannot tell which session asked.
- `--cwd` defaults to a Mac home folder (`/Users/jay`), so pass the chat's real working directory.
- `prompt` refuses a working / needs-input session unless `--queue`.
- `prompt` refuses `sessionId == $GROK_SESSION_ID` unless `--self` (stops this TUI from injecting into itself).
- `prompt` returns `queued: true` as soon as the TUI accepts the message.  It does **not** wait for the turn.
- `--await-reply N` waits for a **new** `turn_started` after the pre-inject snapshot, then that turn to end.  It does not treat a pre-existing idle as the reply.
- `await` (no inject) returns immediately if the session is already idle; if working, it waits for **this** turn.
- Peek/tail/await never `session/load` a live chat (load hangs ~45s).
- `cancel` is a `session/cancel` **notification** after `session/resume`.  Best-effort.  Idle chats ignore it.
- `close` is `session/close`: unload that chat's MCP tools and keep the transcript on disk.  Refuses `$GROK_SESSION_ID` unless `--self`.  Refuses working / needs-input unless `--force`.
- Hourly `com.jay.grok-idle-unload` closes chats that hold MCP processes and sit idle: 30 minutes for a zero-turn stub with no attached client, 4 hours for the rest.  It does not `/delete`.  `/resume` or `grok --resume ID` reloads tools.
- The idle-unload script reads its thresholds (`GROK_IDLE_UNLOAD_STUB_MINUTES`, `GROK_IDLE_UNLOAD_HOURS`) and its other knobs (`GROK_IDLE_UNLOAD_HELPER_TIMEOUT_SEC`, `GROK_IDLE_UNLOAD_BUDGET_SEC`, `GROK_IDLE_UNLOAD_USE_LIST`) from the environment today.  That is an OPS-1102 conformance site:  the environment is never a source (owner, Nov 22, 2026), so do not add environment overrides;  a threshold change belongs in Infisical once the script reads it from there.

## Off the Mac

There is no cloud hop into the Mac TUI any more:  the seat gateway that carried it is retired.  A seat on the server or in the cloud reaches a Grok chat through the wake router (post to GROK with `to`).  If a chat must be handled by hand (peek, cancel, close), ask a Mac seat to run `grok-drive.py`.

## Do Not

- Start a second `grok agent serve` or bind `:2419`.
- `session/load` a chat the TUI already has open.
- `--wait` on ACP for a live TUI reply (the wait *is* that TUI turn).
- Auto-deny a `needs-input` permission.  Surface `pendingTool` and let the TUI
  operator decide.
- Prompt this process's own `$GROK_SESSION_ID` without `--self`.
- Resume a quit chat headless, or drive a chat by hand while the router can deliver to it.
