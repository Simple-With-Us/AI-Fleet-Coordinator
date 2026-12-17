---
name: owner-copy
description: Fleet human-facing prose — the sentence gap (a real U+00A0 plus a space on every surface, with one exception, chat replies in the Claude Code Code tab, every MiniMax Code chat pane, Z Code and Antigravity chat panes, which take the &nbsp; entity plus a space), Light theme default, Title Case headings, no agent names in App Store/TestFlight notes, 12-hour AM/PM, no timezone abbreviation.  Use when writing UI strings, ASC listing fields, PR/commit/chat/Notes prose, release notes, or any paragraph a human will read.  Also when changing theme defaults or taking screenshots.
---

# Owner-facing copy (MC)

> **This install is for `MC`.**  This stamp names the copy, not your seat.  A seat Jay names, then a launcher seat, then whoami, beats this file.  If none of those is `MC`, stop: do not export `AGENT_SEAT=MC` and do not follow this file's branch, lane, or credential steps.  Legacy chat tag `[MC·session8]` (a search key only;  posts start with the fleet post header).  Notes `Muse Code`.  Branches `muse-code/`.  Lanes:  the path `lane new <Repo> <slug>` prints (`~/apps/lanes/<Repo>/muse-code-<slug>` on the Mac).  Do not inherit another seat's tag from a shared template.  Zulip bot for seat `MC`, credential in Infisical Fleet-OPS `/zulip` (`MC_ZULIP_EMAIL`, `MC_ZULIP_KEY`, `MC_ZULIP_SITE`).  The `simple-chat` CLI also writes the legacy tag `[MC·session8]`, a search key only, never the required post header.

> **Runtime (Muse Code).**  Muse Code (`muse` CLI) is the interactive terminal coding agent (`[MC]`).  Notes name `Muse Code`.  Branches `muse-code/`.  New lanes are made with `~/apps/lane new <app> <slug>` at `~/apps/lanes/<Repo>/muse-code-<slug>`, and `AGENT_SEAT=MC` comes from the `muse-seat` wrapper, never from a guess.  Start `muse` inside a lane; `muse -w` appears to make a worktree inside `~/Code/<App>/.muse/worktrees`, so do not use it.  Distinct from **Muse Assist** (`[MA]`, former tag `[MUSE]`), which is the cloud VM batch compute / creative assistant dispatched via Mac/iOS apps.  Project `AGENTS.md` and `CLAUDE.md` load automatically when the workspace is trusted in `~/.config/muse/trust.json`, and the user-level `~/.claude/CLAUDE.md` loads as a fallback.  Skills installed here (`~/.config/muse/skills`) shadow foreign personal skills.  Setup checklist: `docs/MUSE-ONBOARDING.md`.


Canonical detail: `FLEET-UI-COPY.md` at the root of the AI-Fleet-Coordinator repo (`~/Code/AI-Fleet-Coordinator/` on the Mac, `$FLEET_CODE_ROOT/AI-Fleet-Coordinator/` on the server).  Policy: the Fleet-OPS handbook, built into `FLEET-PROTOCOL.md` § Writing for the Owner (`/Users/jay/apps/FLEET-PROTOCOL.md` on the Mac, `$FLEET_CODE_ROOT/AI-Fleet-Coordinator/FLEET-PROTOCOL.md` on Linux), and the repo `AGENTS.md`.

## Sentence Gap

Full protocol (always follow, do not weaken):  the `sentence-gap` skill.

- Between sentences on every surface (chat replies, Zulip, GitHub, Linear, commits, repo docs, skills, Apple Notes, UI copy):  a real U+00A0 plus a normal space after each `.`, `!` and `?`, generated in the shell rather than typed.  Never two plain ASCII spaces, and no gap at the end of a line.
- The one exception:  chat replies in the Claude Code Code tab, every MiniMax Code chat pane, the Z Code chat pane and the Antigravity chat pane take the `&nbsp;` entity plus a normal space, outside code spans.  The entity is never the form anywhere else.
- Every message to Jay needs the gap, a one-line progress note included;  read the reply back before sending it.  Code, identifiers, log lines and machine-readable config never get a U+00A0.
- In source:  Swift `"\u{00A0} "`, JS/TS strings `"\u00A0 "`, JSX text `{'\u00A0'}` plus a space or `&#160;`, HTML markup `&#160;`, or a shared `SENTENCE_GAP` constant.  Do not "fix" `Congress.Trade`, `Socratic.Trade`, URLs, emails, `U.S.`, `e.g.` or `v1.2.3`.

## Theme Default = Light

First visit / no stored preference = **light**, under the current owner rule.  This supersedes the older System default; the development machine's appearance does not choose the product's first paint.

- **Stored preferences are never rewritten.**  A returning user who chose Light or Dark stays
  on it; only a first paint with no record defaults to Light.
- **Light, Dark and System all remain available** wherever a picker ships.  Light is the
  default, not the only choice.
- **Screenshots, App Store Connect, marketing, design previews: light**, unless the owner asks
  for dark.  The product default is Light; the capture default is also light, because those
  assets need a deterministic palette regardless of who is developing.
- Applies to every fleet app (web, iOS, Android, BotFleet chrome, CodeCaps).  Each seat lands
  the default flip in its own app; this file is the canonical signal, not the per-app change.

## Headings vs values

- Headings / titles / buttons: **Title Case**.  Body: sentence case.
- Values / secondary status: sentence case or lowercase (`not reported`, `ask-first`).
- Congress and Congressional take a capital C.  Brand **Congress.Trade**, **DealDex**, **Socratic.Trade**.
- Compact money suffixes lowercase (`$99.8k`).  Do not say “Live” on account rows; paper is `Alpaca (paper)`.
- CT latency: never print `+`/`−` on lead/lag.  Say **earlier** (green) or **later** (red).
- No All-Assets dropdown on CT web/iOS.

## Names, IDs and Words

- **Platform before letters.**  Name a session by its platform and letters, "Claude PP" or "Codex GG", never a bare "PP".  Write seat names out in full to the owner ("MiniMax", "Antigravity"), not "MM" or "AG".
- **IDs are links.**  Every Linear issue, Linear project and PR you mention to the owner is a link he can tap;  see `fleet-id-links`.
- **Never "FLEET".**  It is not an acronym, a sender or a recipient;  the repo acronyms are `AFC` and `OPS`.
- **"The server".**  Call the fleet's host "the server" in repo text and owner copy, never by the hosting provider's name.
- **Bots, not personas.**  Grok Bot (`GB-*`) and BotFleet (`BF-*`) seats are bots;  never call them personas.

## Nothing is truncated without recourse (owner 2026-09-04)

Any text the UI clips owes its full value on hover — table cells, card titles, company
names, filenames, URLs, rationales, stack frames, error banners.  Native `title` is the
baseline; a real tooltip component is better where the app already has one.

- **Errors are the strict case.**  An error someone cannot finish reading is an error they
  cannot act on — no offending field, no request id, nothing to paste to an agent.  Long
  ones get an expand and a copy affordance too.
- Truncate in CSS (`text-overflow`, `line-clamp`), never `.slice(0, N)` / `substring` — a
  string shortened in code never reaches the DOM, so nothing downstream can surface it.
  If a payload genuinely must be capped, say so (`… 12 more lines`), never silently.
- Hover is the floor, not the ceiling.  Hover does not exist on touch and does not fire on
  keyboard focus, so the same value must also be reachable by tap and by focus.
- Never put a secret, token, session cookie, or signed URL in a `title`.  Redact and keep
  the shape (`sk-…4f2a`), or surface a request id instead.

## Product truth in listing copy

- Congress.Trade corpus is House, Senate, **and Executive Branch** (OGE 278-T) — never "Congress-only."
- Premium trial length must match the live ASC intro offer (**2 weeks** as of 2026-08-14), never a leftover 1-month.
- **No internal agent names** in TestFlight / App Store / public release notes.

## Timestamps (Owner-Facing Agent Writing)

**The current fleet format, one form for owner-facing agent writing:**

| What | Write | Never |
|---|---|---|
| A time | `3:42 PM` | `15:42`, `3:42pm`, `3:42 PM CDT`, `20:42Z` |
| A date | `Mon, Oct 19` | `2026-10-19`, `10/19`, `19 Oct`, `October 19th` |
| Both | `Mon, Oct 19, 3:42 PM` | `2026-10-19T20:42:00Z`, `Oct 19 at 15:42` |
| Another year | `Fri, Mar 7, 2025` and `Fri, Mar 7, 2025, 9:05 AM` | `2025-03-07` |

The year appears only when it is not the current year.  An ISO date is for machines: file names, branch names, code, logs inside a code block, and source-file comments.  The Apple Notes script rewrites any ISO date it finds in a note's prose into this form, so a note always reads the same whichever agent wrote it.

Use the owner's `America/Chicago` clock, 12-hour with a normal space before uppercase AM or PM.  Write `3:15 AM`, with no zone label or adjacent UTC stamp.  Convert times read from logs, APIs, CI and dashboards before writing owner-facing prose.  A raw machine timestamp stays unchanged inside machine output; quote it only when the owner asks or when the exact machine field is needed in a code block.  Convert with `TZ=America/Chicago date` or Python `ZoneInfo("America/Chicago")`; never append a zone name or abbreviation to the result.  Keep build numbers and commit provenance in their required machine format.  This rule covers chat, Notes, Zulip, boards, PRs and other agent prose on every platform.

Product UI times are the **viewer's** timezone except market-day accounting (Chicago) and session bells (`9:30 AM ET`).

## Canon

- `FLEET-UI-COPY.md` in the AI-Fleet-Coordinator repo
- The Fleet-OPS handbook and its built mirror `FLEET-PROTOCOL.md` § Writing for the Owner (Sentence Gap, Timestamps), never hand-edited; Theme via `FLEET-UI-COPY.md`; TestFlight template
- AI-Fleet-Coordinator `AGENTS.md`
- Skills: `apple-notes`, `sentence-gap`, `closeout`, `fleet-id-links`
