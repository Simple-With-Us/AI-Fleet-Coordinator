# Antigravity wakes: the Operator reaching a specific Antigravity conversation

Owner request, Sun, Nov 8, 2026 (AFC-665):  configure the Operator's session letters, catalog
discovery and HTTP wake bridge so Antigravity (`AG`) works equally well on the server and on the
Mac alongside all other platforms.

## The chain, end to end

This is the AFC-665 bridge's chain, kept as a record.  Neither host runs the bridge (see
Arming the wake), and AG wakes go through the one wake router (`zulip-wake-routing.md`),
whose AG delivery is `deliver_local` in `scripts/simple_tools/antigravity_wake.py`.

    Zulip tag @AG or DM ag-bot
      -> the listener that holds the seat records the message in the seat inbox
      -> [seat.AG] wake = "http" POSTs simple-tools-wake/1, bearer-signed with AG_ROUTINE_KEY
           -> ag-wake-bridge on the target host (tailnet or loopback address, port 8792)
                validates the contract, remembers the wake id (dedupe),
                resolves the lettered target conversation from the Operator registry
                (topic words over the title, else the most recent live conversation on that host),
                and runs the delivery command in that conversation
                    agy --conversation <uuid> -p "<[AG·wake] ... thread link ...>"

The delivered prompt carries metadata only (channel, topic, the Zulip link, the wake id):  a
message body is never quoted into a prompt, matching the wake alerter and the retired `zc-wake-bridge`
discipline.  The woken agent reads its own inbox with `simple-chat inbox --peek` and answers in
the thread.  Wakes held back by the seat's budget, and messages that arrive while no delivery ran,
stay in the inbox; nothing is lost when the bridge is down, and a wake id is marked seen only
after the POST is handled.

## Which chats a wake can reach (AFC-1071)

The Antigravity app and the `agy` CLI keep their chats in two separate stores on a host:
`~/.gemini/antigravity` for the app and `~/.gemini/antigravity-cli` for the CLI.  Both have a summary
row for each chat, so the letter registry knows both kinds, but `agy --conversation <id>` opens
only a chat of its own store.  Asked for one of the app's, it exits 1 with `trajectory not found`
before anything runs, and its 1.5.20 changelog says the same of its editor (ACP) mode.

- When the app/hub store has a live local `agentapi` wrapper (`<store>/bin/agentapi`) and a
  private daemon file (`<store>/daemon/ls_*.json`, regular file, mode `0600`, owned by the
  running user, PID owns the recorded loopback listener; store and bin directories must be
  owner-controlled), `deliver_local` first reads exact-target conversation metadata and then delivers via
  `agentapi send-message` (route `agentapi`, clean env with `ANTIGRAVITY_LS_ADDRESS` and
  `ANTIGRAVITY_CSRF_TOKEN` never logged or returned) and `exclude_non_interactive` keeps those
  chats eligible.  This matches the server's `hub-2.39.0` deployment, where all live
  conversations reside under `~/.gemini/antigravity` and `~/.gemini/antigravity-cli/conversations`
  is empty.  The metadata read proves the target even when its storage does not resemble CLI files.
  Only an exact structured metadata NotFound is `agentapi-chat-not-found` (unaddressed wakes
  can repick).  Any ambiguous send result is unknown, not a no-turn receipt, and is never repicked.
  Complete stdout is parsed only within a 1 MiB cap; oversized or malformed send output is unknown.
- Without a live local hub daemon, a chat that is only in the app's store is refused before
  anything is launched, as `conversation-app-only`.  It says nothing ran, and an unaddressed
  wake is picked again at once (`TARGET_INELIGIBLE`).  A chat the CLI imported has its own copy
  in the CLI's store and continues to use `agy --conversation` (route `resume`).
- A chat whose recorded workspace folder is gone is refused before anything is launched, as
  `session-cwd-gone`:  its summary row names no working directory that still resolves, so there
  is nowhere to run the turn.  It says nothing ran, and an unaddressed wake is picked again at
  once (`TARGET_INELIGIBLE`);  later unaddressed picks skip that chat for the router's ineligible
  memory time (1 hour).  A wake addressed to that chat ends `dead` with the code.
- A copy means a conversation file (`conversations/<id>.db` or `.pb`, or `implicit/<id>.pb`).  A
  `brain/<id>` folder alone is not one:  checked on December 22, 2026 with `agy` 1.6.2 in an empty
  home folder, the CLI answers `conversation "<id>" not found` for an id that has only the
  folder, and gets past the lookup for the same id while its database is there.
- `conversation-not-found` after a launch is the CLI's own `error: conversation "<id>" not found`,
  and `resume-chat-not-loaded` its `trajectory not found`.  Before this both read `resume-exit-1`.
- In the 14 days to December 22, 2026, all 56 of the server's `resume-exit-1` answers for this seat
  were app chats, and the CLI's own log of each run had that `trajectory not found` line.

## What is built and tested (AFC-665)

- `scripts/ag-wake-bridge`:  the HTTP receiver, the dedupe store, the target resolver and the
  delivery executor.  State lives under `~/.local/state/ag-wake/` (0700):  `routine-key` (0600,
  the only secret), `config.json` (the delivery switch, `target_host` and command template),
  `seen.json` and `delivery.jsonl`.  `ag-wake-bridge deliver --wake-id ... --topic ...` runs one
  delivery by hand using the same code path as the POST handler.
- `scripts/simple_tools/server/ag-wake-bridge.service`:  the systemd unit template for the server
  (port 8792).  On the Mac, `ag-wake-bridge serve --bind 127.0.0.1 --port 8792` ran with
  `target_host` set to `"mac"` in `~/.local/state/ag-wake/config.json`.
- Registry settings for a hook:  a letter hook is launched with no profile, so the shared letter client binds
  its own read-only Infisical service token from the host's protected store before reading only
  `SIMPLE_TOOLS_OPERATOR_REGISTRY_URL` and its key from AFC `prod:/operator-registry`.  The managed
  `~/.local/bin/platform-letter` wrapper no longer sources a registry env script; see the
  [current bootstrap and host acceptance contract](../rollouts/afc-785-letter-bootstrap.md).
  Inherited URL/key values never replace this consumer's refused bootstrap.  The letter client never reads
  a registry env script.  `platform_letter.with_registry_env` remains the wake delivery's helper
  (the bridges' own delivery calls), not the hooks'; each bridge retains its own approved binding.
- Target rules:  target IDs must match a strict UUID regex (`TARGET_RE`), sub-agent conversations
  (`parent_conversation_id` or `nesting_depth > 0` in `conversation_summaries.db`) and killed
  conversations (`killed != 0`) are skipped, sessions on another host (`verified_host`) are
  skipped, and a conversation held by an active delivery lock answers `session-busy`.

## Arming the wake

1. Mint `AG_ROUTINE_KEY` into Infisical Fleet-OPS `/zulip` (32+ characters) with a scoped Infisical service token that can write that one folder (`service-tokens`).
2. Write the same value to `~/.local/state/ag-wake/routine-key` (mode `0600`):  that file is the bridge's own store, and the value the listener carries in its environment is a copy of the one minted into Infisical, never a hand-set value.
3. Configure `~/.local/state/ag-wake/config.json` with `{"delivery_enabled": true, "target_host": "server"}` on the server (or `"target_host": "mac"` on the Mac).
4. In the listener config, set `[seat.AG]` `wake = "http"`, `url_env = "AG_ROUTINE_URL"` and `key_env = "AG_ROUTINE_KEY"`;  the listener's environment carries the copy the host synced from Infisical `/zulip`, and the read's own scope check still decides what the token may read.
5. Start `afc-ag-wake-bridge.service` and verify `curl -s http://127.0.0.1:8792/health`.
