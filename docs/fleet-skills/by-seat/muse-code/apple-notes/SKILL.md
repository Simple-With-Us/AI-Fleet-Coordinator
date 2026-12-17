---
name: apple-notes
description: >-
  Write, read and fix owner-facing Apple Notes in the `Coding` folder — plans, designs, reviews, handoffs, rollouts, living Completion notes, and static notes such as the Background Jobs Master List.  Use whenever an agent produces something the owner needs to read, not only when they say "Notes."  Works the same on the Mac, the server and cloud seats (simple-notes or the notes_* tools).  Title [TEAM_KEY, Agent] Topic (Title Case) with a refreshed timestamp.
---

# Apple Notes (Universal)

> **This install is for `MC`.**  This stamp names the copy, not your seat.  A seat Jay names, then a launcher seat, then whoami, beats this file.  If none of those is `MC`, stop: do not export `AGENT_SEAT=MC` and do not follow this file's branch, lane, or credential steps.  Legacy chat tag `[MC·session8]` (a search key only;  posts start with the fleet post header).  Notes `Muse Code`.  Branches `muse-code/`.  Lanes:  the path `lane new <Repo> <slug>` prints (`~/apps/lanes/<Repo>/muse-code-<slug>` on the Mac).  Do not inherit another seat's tag from a shared template.  Zulip bot for seat `MC`, credential in Infisical Fleet-OPS `/zulip` (`MC_ZULIP_EMAIL`, `MC_ZULIP_KEY`, `MC_ZULIP_SITE`).  The `simple-chat` CLI also writes the legacy tag `[MC·session8]`, a search key only, never the required post header.

> **Runtime (Muse Code).**  Muse Code (`muse` CLI) is the interactive terminal coding agent (`[MC]`).  Notes name `Muse Code`.  Branches `muse-code/`.  New lanes are made with `~/apps/lane new <app> <slug>` at `~/apps/lanes/<Repo>/muse-code-<slug>`, and `AGENT_SEAT=MC` comes from the `muse-seat` wrapper, never from a guess.  Start `muse` inside a lane; `muse -w` appears to make a worktree inside `~/Code/<App>/.muse/worktrees`, so do not use it.  Distinct from **Muse Assist** (`[MA]`, former tag `[MUSE]`), which is the cloud VM batch compute / creative assistant dispatched via Mac/iOS apps.  Project `AGENTS.md` and `CLAUDE.md` load automatically when the workspace is trusted in `~/.config/muse/trust.json`, and the user-level `~/.claude/CLAUDE.md` loads as a fallback.  Skills installed here (`~/.config/muse/skills`) shadow foreign personal skills.  Setup checklist: `docs/MUSE-ONBOARDING.md`.


Every host has the same tool set: `simple-notes` (CLI) and the `notes_*` MCP tools, verb for verb: `create`, `update`, `pin`, `unpin`, `read`, `list`, `status`, `log` (AFC-486, `docs/protocols/operator-notes.md`).  On the Mac they run the helper below directly; on the server and from cloud seats they go through the Operator's notes queue to a runner on the Mac and wait for its answer.  No Notes request goes through Zulip.

```bash
simple-notes create "[AFC, Claude] Topic" --body-file body.md
simple-notes read "⭐️ Background Jobs Master List" --format html > list.html   # edit list.html, then:
simple-notes update "⭐️ Background Jobs Master List" --html list.html
simple-notes list --query "AFC"
simple-notes log --since-hours 24
```

- **Who may change what.**  A create's title carries your own agent name.  Update, pin, unpin, read and list work on any Coding note: fixing formatting across other agents' notes is expected.  An update never creates a note whose title is not yours (a missing one answers `not_found`).
- **Read before you rewrite.**  `read --format html` returns the content without the title, date and Session rows (the helper writes those on every save), ready to send back with `update --html`.
- **The helper formats and logs every write**, wherever it came from (date row, Session row, sentence gaps, fleet dates, links).  `simple-notes log` shows who changed which note and what was reformatted.

Notes.app does not render raw Markdown.  The helper converts MD → HTML.  Pass `--html` only when you already have Notes-safe HTML.

## Links (the helper does this for you)

Write the reference the way you would say it and the helper links it (owner 2026-10-25: "links everywhere and prefer apple notes have them even").

- `OPS-1000` becomes a link to that Linear issue.  `PR #957` becomes a link to that pull request, and the text is normalised to the house form `PR #N`.  A list works too: `PRs #380, #386 and #389` becomes one link per number, and a file count that follows a list is not one of them.
- A pound sign means a pull request and a hyphen means a Linear issue, so `AFC#957` is a pull request in `AI-Fleet-Coordinator` and `AFC-547` is the Linear issue of that team.  There is one Linear team per repository: `AFC` is `AI-Fleet-Coordinator`, `OPS` is `Fleet-OPS`, `CTS` is `congress-trading-shared`.
- A bare `PR #N` is read from the block it sits in: a repository named next to it, the subject of a table row, the one team the block names, the nearest repository named near it, the team key in the note title, and the fallback repository.  When the block names two repositories and the reference names none of them, it stays plain text, because a link to the wrong repository is worse than no link.
- A `CTS` issue is implemented in `Congress.Trade`, `Socratic-Trade` and `Usage-Monitor` as well, so the helper asks GitHub which of them holds the number, and leaves the reference alone when none of them does.
- Left alone: code spans, fenced blocks, an identifier inside a URL, a hand-written link (never doubled), and an identifier that is not a Linear issue, such as `SRV-S07`.
- The helper says what it linked on stderr (`notes: linkified:  2 project references and 1 pull request reference became links`) and logs the counts under `reformatted.links`.
- `NOTES_LINKIFY=0` turns the step off for one run.

## Helper (Mac Only)

```bash
~/apps/apple-notes-coding.sh "Title" "plain body"
~/apps/apple-notes-coding.sh "Title" --html /path/to/body.html
~/apps/apple-notes-coding.sh --update "Title" "body"
~/apps/apple-notes-coding.sh --update "Title" --html /path/to/body.html
~/apps/apple-notes-coding.sh --pin-only "Exact Title"
~/apps/apple-notes-coding.sh --unpin-only "Exact Title"
```

Also: `--notify` / `--pushover`, `--needs-owner` / `--action-required`, `--summary "real summary"`, `--pr "18"`.  The summary is optional and only for long notes: a readable `Summary:` paragraph of up to 4-5 sentences that adds context beyond the title, never a restatement of it.  The helper skips a summary on a note under 800 characters of body text (`APPLE_NOTES_SUMMARY_MIN_BODY_CHARS` adjusts the floor), one that mostly restates the title, or one over 20% of the note length (`APPLE_NOTES_SUMMARY_MAX_PCT` adjusts the share), so a short note gets no block.

Default is headless pin via the `Pin Coding Note` shortcut (no focus steal).  Do not `APPLE_NOTES_ACTIVATE=1` unless the owner is sitting at the Mac.

**A big body goes on stdin or in a file, never as an argument.**  The command line holds 1048576 bytes for everything it carries, so a body that does not fit dies with `Argument list too long` (exit 126) before the note is written, and the note keeps the content it already had.  Pipe the body in (`helper "Title" < body.md`), which renders Markdown, or name a Notes-safe HTML file (`--html body.html`), which is inserted as HTML and never parsed as Markdown; the title is short and stays an argument.

There is no GUI fallback.  When the Shortcut does not pin, the helper prints `pin skipped: ... note saved unpinned` on stderr and the create or update still succeeds (exit 0); `--pin-only` exits 4.  Nothing brings Notes to the front except an explicit `--activate` or `APPLE_NOTES_ACTIVATE=1`.  `--pin` and `APPLE_NOTES_PIN=1` are accepted and change nothing.  Never loop on a failed pin: one pin or unpin Shortcut runs at a time across processes, a run that timed out is not repeated, and `APPLE_NOTES_PIN=0` skips pinning when you only need the write.  The `notes_create` and `notes_update` results and `simple-notes` carry a `pin_skipped` reason when that happened, so "done" with `pin_skipped` means the note is saved but not pinned.

**Pass your session id and identity.**  Every `notes_create` / `notes_update` call, every `simple-notes` write and `apple-notes-coding.sh` need your native session id, and they refuse without one.  The full rule (the order of `--session`, `AGENT_SESSION` and each platform's variable, cloud seats, the exempt seats and engine-only CLIs) is in `board-ops`, Pass Your Session Id.  On the `notes_*` tools always pass `session` and `identity` explicitly, because an MCP server may not inherit your platform variable; `simple-notes` takes `--identity <SEAT>` (the same as `--as`).  Notes get a small `Session: <id>` line under the timestamp.  A chat tag such as `session8` is not a session id and is refused.

## Title

```
[TEAM_KEY, Agent] Topic
```

- Team key first, then the agent, then the topic in Title Case (owner 2026-10-19: never the app's long name, never the seat's long name).
- Agent is your verified seat’s canonical Title Case `notesName`, such as `Codex` or `Claude`; the exact uppercase seat tag is compatible.
- Multi-app: `[ST, CT, Agent] …` (impact order).
- No date in the title.  No word "session".  Do not repeat the title as an H1 in the body.

| Acronym | App |
|---------|-----|
| UM | Usage-Monitor |
| ST | Socratic.Trade |
| CT | Congress.Trade |
| CTS | congress-trading-shared |
| DD | DealDex |
| PS | Personal-Site |
| AFC | AI-Fleet-Coordinator (this repo / Mac collab / skill pack) |
| OPS | Fleet-OPS (sibling identity; do not invent a checkout here) |
| AR | Autorotate |
| CL | ContactLogo |
| BF | BotFleet |
| HH | HogHunter |
| C | Clutch |
| CC | CodeCaps |
| FL | FleetLink |
| SWU | Simple-With-Us |

These are the 16 Linear team keys (`board-ops` carries the same list); `linear_list_teams` prints the live one.

## Second body row

The helper injects/refreshes:

```
Sun, Aug 9, 3:52 PM · PR #18
```

America/Chicago time, no leading zeros, with a space before uppercase AM/PM.  Refresh on every `--update`.

Then: type line (`Completion` / `Plan` / `Review` / `Design` / `Handoff` / `Rollout` / `Incident` / `Fleet change` / `Work log`), then content.

Order: `Needs owner` first when applicable, then Problem → What was done → Decisions → Next steps.

Every time you write in the body is America/Chicago, 12-hour with a space and uppercase `AM`/`PM`, with no zone label and no UTC beside it (`10:02 AM`, never `15:02 UTC` or `10:02 CST`); convert log, CI and API times first.  Name seats and sessions the way the owner reads them: the full platform name, then the letters (`Claude PP`, `MiniMax`), never a bare `PP` or a short seat tag such as `MM`.

A real U+00A0 plus a normal space between sentences in the body file you pass the helper (owner ruling 2026-10-23).  Never write the `&nbsp;` entity yourself.  The helper makes the gap for you:  two spaces after a sentence, or one, become a real U+00A0 plus a normal space, and Apple Notes stores that as two ordinary spaces, which is the correct stored form and shows as a wide gap.  Notes takes no other gap character.

## Layout (owner 2026-08-21; updated 2026-10-01 — binding)

Notes.app collapses adjacent top-level blocks.  A wall of text with no air is a bug.  The owner reads these on iPhone.

Both Markdown and HTML are supported natively by `apple-notes-coding.sh` (as an argument, piped via stdin, or via `--html /path/to/file.html`).

- `<h2>` never `<h1>` (the helper already wraps the title as `h1`)
- Spacers (`<div><br></div>`) belong ONLY *between* top-level sections (after headings, after paragraphs, after lists/tables, before the next section).
- **NEVER put `<div><br></div>` inside `<ul>` or `<ol>` lists**: WebKit converts block `<div>` inside lists into empty bullet points (`<li><br></li>`) and breaks numbered list sequences.  Keep list items as clean `<li>` elements.
- When generating Markdown lists, write standard bullets (`* Item`) and numbered steps (`1. Step`).  The helper automatically formats them with clean, tight typography without ghost bullet dots.
- In shell commands, ALWAYS quote your body variable (`"$BODY"`): unquoted `$BODY` causes bash to collapse all newlines into single spaces, creating unformatted single-line walls of text.

Never pass empty `- ` bullets (they render as blank dots).  Put identifiers with underscores in backticks (`merge_commit_sha`) so Markdown italic does not eat the underscores and mash the word (`mergecommitsha`).

## When

Do Notes: plans, design docs, reviews, handoffs, rollouts, **Completion / work-complete** for anything the owner might ask about.

Skip: pure #Work-In-Progress topic chatter, Linear issue edits, routine commit messages, peer-only PR nits.

Open a living work note when substantial work starts.  Always Completion at the end.  Update in place; unpin stale Completion notes when the lane closes (`simple-notes unpin "Exact Title"` or `notes_unpin`).

Background-jobs inventory note is `⭐️ Background Jobs Master List` — refresh that title exactly with `simple-notes update` or `notes_update` when `MAC-LOCAL-PROCESSES.md` changes (Mac only: that inventory covers the Mac's local jobs).

## Canon

- `docs/protocols/apple-notes-title-structure.md`
- Skills: `closeout`, `owner-copy`

### Handoff Reports (Immediate And Living)
When generating a handoff report for a peer agent to take over (e.g. before hitting quota or upon owner stop request):
- **Title Format:** `[TEAM_KEY, Agent] Handoff Report: Short Topic`, in Title Case.  A create's title must start with the `[TEAM_KEY, Agent]` bracket, so a leading `⭐️`, `***` or all-caps `HANDOFF REPORT` is refused.
- **6-Section Body:**
  1. Executive Summary & Objective
  2. Current Work State & Artifacts (worktree path, branch, commit SHA, PR status, dirty/stashed files)
  3. What Was Completed
  4. What Remains to Be Done (actionable numbered list for substitute agent)
  5. Gotchas, Blockers & Open Decisions
  6. Reproduction & Verification Commands
