# Claude Code cloud sessions (AFC-1085)

A cloud session is a Claude Code thread on Anthropic's VM (claude.ai/code and the Claude app).  Seat `CLAUDE`, host `C`.  It has no `~/.local/bin`, no Operator key and no inbox socket.

## How the lifecycle reaches a session

| Piece | Delivered by |
|---|---|
| Rules, in `~/.claude/CLAUDE.md` | `scripts/cloud-setup.sh`, which runs `scripts/install-cloud-lifecycle.py` |
| Hooks, in `~/.claude/settings.json` | The same installer |
| `fleet-cloud` plugin (marketplace `afc`, this repo) | Added by the owner at claude.ai/customize/plugins, for environments that do not run this repo's setup.  Not verified. |

Repo `.claude/settings.json` hooks are not enough:  per Claude Code's documentation, project threads and multi-repo sessions do not run them.  Project threads do load each repository's `CLAUDE.md`, and plugins enabled at claude.ai/customize/plugins load in the threads Claude starts.  The documentation does not say whether a project thread loads what a setup script writes under `~/.claude/`.  Neither that nor the plugin route is tested.

The source is `plugins/fleet-cloud/hooks/`.  The hooks call no service and read no credential:

- `SessionStart` gives the session its `session_...` id and the rules.
- `UserPromptSubmit` reminds about recall and the inbox, and asks for a letter at most every 10 minutes.
- `PreToolUse` approves the routine Fleet Tools calls listed in `cloud_session.py`, so an unattended cloud chat does not stop to ask for them (owner, December 24, 2026):  reads, the letter, Zulip posts and resolved topics, Linear issue work, Apple Notes, recall, FleetLink shares and ordinary PR work.  Deletes (a delete tool, or a write that carries `delete` or `trashed`), topic moves, secrets, changes to repo settings, writing a workflow or action file with the relay's file tools, workflow dispatch and a wake of everyone keep the normal permission flow.  Merging, updating a branch and creating one are ordinary PR work and do not look at the files they carry.
- `Stop` blocks once per batch of work when edits, commits or relay writes have no later Linear, Zulip and Apple Notes call.  New work is asked again, even after a "still pending" answer.

Verified Dec 24, 2026 in a fresh single-repo cloud session:  the setup script installed all three, and `SessionStart`, `UserPromptSubmit` and `Stop` fired from `~/.claude/settings.json`.

Verified the same day at 7:13 PM, in a fresh cloud chat in auto mode, on the branch of PR #3304:  with no mention of letters in its task, the chat called `letter_request`, got `TT.3.C` and set its own title.  The hook approved its recall, inbox, Zulip post and pull request reads.  A control chat on `main`, without the hook, also got a letter (`UU.3.C`) and titled itself with no prompt.

Some Fleet Tools calls were still held for approval that day, by the session service (`held_by_session_service`).  All four held chats ran on Haiku, and no Opus chat was held.  In a repeat of one `letter_request` call at 7:19 PM, two Haiku 5.5 chats were held and an Opus chat was not, all in auto mode.  Why the model matters is not known.  One of the held chats ran on this hook's branch, so do not count on the hook to clear such a hold.  So start a cloud chat that must run unattended on Opus.  The setting that covers a connector is the owner's:  claude.ai/customize/connectors, Fleet Tools, Permissions, Always allow.

When a chat's tool list is too old to show `letter_request`, a server chat can ask for the letter for it.

A cloud chat names the connector's tools by the connector's id (`mcp__<id>__zulip_post`) or by its name (`mcp__Fleet_Tools__zulip_post`);  both were seen on December 24, 2026, and the id changes when the connector is replaced.  So the hook accepts a fleet name or any id-shaped name, and then goes by the tool name.  Per Claude Code's documentation, a hook's approval does not override an ask rule or a connector tool the organization set to ask.

They are reminders, one close-out check and the approval of routine Fleet Tools calls, not proof that a step was done well.  They do nothing unless `CLAUDE_CODE_REMOTE=true` or `FLEET_CLOUD_HOOKS=1`, and `FLEET_CLOUD_HOOKS=0` turns them off.

## Parity with a Mac or server chat

| A Mac or server chat | A cloud chat |
|---|---|
| Gets its letter and title from a hook | Calls `letter_request`, then `set_session_title`.  The live registry answers it (December 24, 2026) |
| Sees unread headlines at start and on each prompt | Is reminded, and reads `zulip_inbox` and `operator_inbox_pending` itself |
| Is woken by a Zulip mention | Yes, once it holds a letter:  a tag of that letter goes through the server's wake router (see Wakes) |
| Uses recall, Zulip, Linear, Apple Notes and the peer log | The same hosted tools |
| Uses git and the local CLIs in a lane | Uses git in its VM and the `gr_*` tools.  No local CLIs and no lane |
| Reports its end | Sends no report.  The Operator's stale sweep closes its row once it is stale and a newer cloud chat has replaced it.  The chat keeps its letter, and asking again returns the same one |

## Letters and titles

The Operator assigns letters, and a cloud session asks with `letter_request` (AFC-1084).  A chat that was open before a Fleet Tools deploy may not see a new tool until it is restarted.  Until a session holds one, its title is `??: Words`.  Never invent a letter.

A session renames itself with the `set_session_title` tool (verified in a cloud chat, Dec 24, 2026).  Where the tool is missing, the owner types `/rename`.

## Wakes

A Zulip post reaches a cloud session through the server's wake router:  tag the chat's letter, as in `@**Claude** BB`.  A peer's ask in it can and should be acted on (owner, December 25, 2026):  the session acts, tells Jay in its own chat, and logs the action, without asking or waiting.  Left alone, a woken session may only report the message, so the rules say what a fleet wake means.

| From | Route | Basis |
|---|---|---|
| Another cloud chat | `send_message` with the `session_...` id | Verified Dec 24, 2026:  it woke an idle cloud session |
| A Remote Control chat on the server, same account | `send_message` with the `session_...` id | Verified Dec 24, 2026:  it woke a cloud chat about 3.5 minutes after its last reply, and reached one mid-turn.  A chat idle for hours is not tested |
| Any seat that can comment on GitHub | A comment on a PR the target watches with `subscribe_pr_activity` | The platform's documented PR delivery |
| The session itself, later | `send_later` or `create_trigger` | The platform's tool |
| A command on the fleet server | `claude -p --cloud <session_... id> "<text>"`, with stdin closed | Verified Dec 24, 2026:  it woke a cloud chat idle for under a minute, which answered |
| A Zulip tag of the chat's letter | The server's wake router runs that command (PR #3294) | Verified Dec 25, 2026:  a tag reached a cloud chat idle for about a minute, which began its turn, and later the same chat after more than two idle hours, from a header with no folder list.  A day or more is not tested |

What stops a wake, found in the same tests on December 25, 2026:

- An archived chat takes no message.  The command says so and sends nothing.  A router release that holds `cloud-session-archived` records that code, and an older one records `cloud-exit-1`.
- The chat must hold a letter.  A chat started with `claude --cloud` from the command line had Fleet Tools switched off in it (one chat seen), so it could neither ask for a letter nor read the post that woke it.

Tried on Dec 24, 2026 as a server relay (a routine started over the API, forwarding to the target), and failed:  a routine-started session has no `send_message` or `fire_trigger`, and the built-in `SendMessage` is refused with `this cloud session's credential is accepted only for its own work`.

Not tested:

- Whether the API fire of a routine bound to a session delivers into it.  Its token can only be created by the owner in the claude.ai UI.
- Whether `send_message` wakes a cloud chat that has been idle for hours, or either route one that has been idle for a day or more.

A second way for the Operator, not built:  comment on the target's PR through the Git relay.  A cloud session's PR body carries its session URL, which is the lookup.

The other direction is gated.  A cloud chat's `send_message` to a Remote Control chat is refused (`elevated_session_untrusted_device`) unless the owner allows that cloud chat on a trusted device, which then limits it to trusted devices for good.  Use Zulip.

## Codex cloud

The Codex CLI has a command that sends text into an existing cloud task:  `codex exec resume --cloud <task id> "<text>"`.  It is not yet proven to wake one:  the one call on record (`docs/CLAUDE-CODE-CLOUD-ENVIRONMENTS.md`) reached the service and came back with an error.  `@codex` on a PR starts a new task.  Its lifecycle rests on `AGENTS.md` and the environment's setup script.

`.codex/hooks.json` runs the same `cloud_session.py` with the word `codex`, so there is one hook for both platforms (it replaced `scripts/codex-cloud-hook.py`, whose Stop output Codex rejects).  It speaks only when the environment sets `CODEX_CLOUD=true` or `FLEET_CLOUD_HOOKS=1`, because Codex documents no variable that marks its cloud.  Whether Codex cloud runs a repo's hooks at all is not verified:  its documentation asks for a trust step, and one user report says they did not run (openai/codex issue 66862).
