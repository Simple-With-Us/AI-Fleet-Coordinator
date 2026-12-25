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
- `PreToolUse` approves the routine Fleet Tools calls listed in `cloud_session.py`, so an unattended cloud chat does not stop to ask for them (owner, December 24, 2026):  reads, the letter, Zulip posts, Linear issue work, Apple Notes, recall, FleetLink shares and ordinary PR work.  Deletes, topic moves, secrets, repo settings, workflow dispatch and a wake of everyone keep the normal permission flow.  Not yet seen in a fresh cloud chat.
- `Stop` blocks once per batch of work when edits, commits or relay writes have no later Linear, Zulip and Apple Notes call.  New work is asked again, even after a "still pending" answer.

Verified Dec 24, 2026 in a fresh single-repo cloud session:  the setup script installed all three, and `SessionStart`, `UserPromptSubmit` and `Stop` fired from `~/.claude/settings.json`.

A cloud chat names the connector's tools by the connector's id (`mcp__<id>__zulip_post`), not by "Fleet Tools", and the id changes when the connector is replaced.  So the hook accepts a fleet name or any id-shaped name, and then goes by the tool name.  Per Claude Code's documentation, a hook's approval does not override an ask rule or a connector tool the organization set to ask.

They are reminders and one check, not proof that a step was done well.  `FLEET_CLOUD_HOOKS=0` turns them off, and they do nothing unless `CLAUDE_CODE_REMOTE=true`.

## Parity with a Mac or server chat

| A Mac or server chat | A cloud chat |
|---|---|
| Gets its letter and title from a hook | Calls `letter_request`, then `set_session_title`.  The live registry answers it (December 24, 2026) |
| Sees unread headlines at start and on each prompt | Is reminded, and reads `zulip_inbox` and `operator_inbox_pending` itself |
| Is woken by a Zulip mention | Not yet (see Wakes) |
| Uses recall, Zulip, Linear, Apple Notes and the peer log | The same hosted tools |
| Uses git and the local CLIs in a lane | Uses git in its VM and the `gr_*` tools.  No local CLIs and no lane |
| Reports its end | Sends no report.  The Operator's stale sweep closes its row.  The chat keeps its letter, and asking again returns the same one |

## Letters and titles

The Operator assigns letters, and a cloud session asks with `letter_request` (AFC-1084).  A chat that was open before a Fleet Tools deploy may not see a new tool until it is restarted.  Until a session holds one, its title is `??: Words`.  Never invent a letter.

A session renames itself with the `set_session_title` tool (verified in a cloud chat, Dec 24, 2026).  Where the tool is missing, the owner types `/rename`.

## Wakes

A Zulip post cannot wake a cloud session.  A woken session treats a peer message as data and may only report it, so the rules say what a fleet wake means.

| From | Route | Basis |
|---|---|---|
| Another cloud chat | `send_message` with the `session_...` id | Verified Dec 24, 2026:  it woke an idle cloud session |
| A Remote Control chat on the server, same account | `send_message` with the `session_...` id | Verified Dec 24, 2026:  it woke a cloud chat about 3.5 minutes after its last reply, and reached one mid-turn.  A chat idle for hours is not tested |
| Any seat that can comment on GitHub | A comment on a PR the target watches with `subscribe_pr_activity` | The platform's documented PR delivery |
| The session itself, later | `send_later` or `create_trigger` | The platform's tool |
| The Operator daemon itself, to a chat with no watched PR | None yet | It has no `send_message` of its own |

Tried on Dec 24, 2026 as a server relay (a routine started over the API, forwarding to the target), and failed:  a routine-started session has no `send_message` or `fire_trigger`, and the built-in `SendMessage` is refused with `this cloud session's credential is accepted only for its own work`.

Not tested:

- Whether the API fire of a routine bound to a session delivers into it.  Its token can only be created by the owner in the claude.ai UI.
- Whether a `send_message` wakes a cloud chat that has been idle for hours.

Two ways to give the Operator a route, neither built:

- It hands the wake to a Claude session on the server, which calls `send_message`.  Whether a headless `claude -p` has that tool is not checked.
- It comments on the target's PR through the Git relay.  A cloud session's PR body carries its session URL, which is the lookup.

The other direction is gated.  A cloud chat's `send_message` to a Remote Control chat is refused (`elevated_session_untrusted_device`) unless the owner allows that cloud chat on a trusted device, which then limits it to trusted devices for good.  Use Zulip.

## Codex cloud

Codex cloud has no API that sends a follow-up into an existing task (openai/codex issue 65691 asks for one).  `@codex` on a PR starts a new task.  Its lifecycle rests on `AGENTS.md` and the environment's setup script;  whether it runs hooks is not verified.
