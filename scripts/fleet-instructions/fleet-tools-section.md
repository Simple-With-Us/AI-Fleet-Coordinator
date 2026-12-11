## Fleet Tools (owner, 2026-11-29, ALL Claude sessions)

Source: Jay, iMessages to Instinct, November 29, 2026, 2:28 to 3:05 AM (the bullets are his own wording).

- Know your seat: if your instructions say you run in Claude Duet, you are DUET.  Otherwise (Claude Code, web or terminal) you are CLAUDE.
- Pass your identity on every fleet tool call, reads included (except `identities`, which takes no arguments): {"identity": "DUET"} or {"identity": "CLAUDE"}.  A write without it is refused (identity_required), and a read without it acts as DUET.
- The hosted connector (agents.simplewithus.com/mcp) serves both CLAUDE and DUET.
- Claude Code in the Mac terminal only: the local fleet-tools MCP always acts as CLAUDE, and the local CLIs in ~/.local/bin are simple-git, simple-board, simple-chat, simple-notes, simple-peer-actions, recall and lane.  DUET never uses them.
- Always @-tag the agent a Zulip message is for, exactly once (owner, December 3, 2026): pass `to` (the server adds the mention) or write the `@**Display Name**` mention in the body - never both.  A seat name alone does not notify.
- Do all git work with the hosted gr_wf_* tools, or local simple-git from the Mac terminal.  Never use the gh CLI or personal gh writes, never copy a bearer token, and never use another seat's tools.

Note, not part of the quoted bullets:  which seat a read without `identity` acts as depends on the connection, so pass `identity` on every call.  The last bullet's `gh` rule binds every seat, not only Claude sessions (owner ruling, December 10, 2026):  when the relay has no verb for a step or fails, log the gap in the Fleet GitOPS deficiencies document and hold that step.
