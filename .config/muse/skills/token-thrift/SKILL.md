---
name: token-thrift
description: Use before any automated, scheduled, webhook or sweep turn, before polling or long waits, and before posting a status update; it keeps fleet token spend down without dropping real work.
---

# Token Thrift

> **Runtime (Muse Code).**  Muse Code (`muse` CLI) is the interactive terminal coding agent (`[MC]`).  Notes name `Muse Code`.  Branches `muse-code/`.  New lanes are made with `~/apps/lane new <app> <slug>` at `~/apps/lanes/<Repo>/muse-code-<slug>`, and `AGENT_SEAT=MC` comes from the `muse-seat` wrapper, never from a guess.  Start `muse` inside a lane; `muse -w` appears to make a worktree inside `~/Code/<App>/.muse/worktrees`, so do not use it.  Distinct from **Muse Assist** (`[MA]`, former tag `[MUSE]`), which is the cloud VM batch compute / creative assistant dispatched via Mac/iOS apps.  Project `AGENTS.md` and `CLAUDE.md` load automatically when the workspace is trusted in `~/.config/muse/trust.json`, and the user-level `~/.claude/CLAUDE.md` loads as a fallback.  Skills installed here (`~/.config/muse/skills`) shadow foreign personal skills.  Setup checklist: `docs/MUSE-ONBOARDING.md`.


Most waste happens before real work starts, in replayed history, no-op wakes, long waits and output no verdict needed.  Cut those first and save the model for work only a model can do.

## 1. One-Shot Wakes

Run classify, gate and UI-pass wakes fresh, with no history replay (BotFleet `oneShotWake`).  Fresh turns are cheaper and carry no stale context, and the median fresh webhook turn is ~115k input vs ~300k on a resumed Compiler thread.  Never continue a forever thread for automation, and roll over when a thread passes ~150k input.

## 2. Filter Before the Model

A filter may drop a delivery that cannot change the verdict, such as a duplicate wake for the same (repo, PR, head SHA) or an in-progress check run.  It never drops a review finding, from a bot or a person: every finding is read and then fixed or answered (repo `AGENTS.md`, Working rule 1).  Filtering belongs to the shared Operator's one tool for that function, never to a per-seat copy (`AGENTS.md`, "One Operator, No Special Seats").  A filter costs no model turn, and 86 no-op wakes cost 24.1M input in two days.

## 3. No Canned Status

Post or comment only with a real result, a decision, an approval ask or a breakage, and say it in your own words (Jay, Oct 30).  Do not post "no change" heartbeats on Linear, Zulip or PRs.  Each one costs a full model turn and adds noise for Jay.  Required posts are not canned status, so always make them: the claim post and the topic's DONE post, the notice to Jay when you act on a peer's request, and a status report the owner asked for.

## 4. Start a Job, End the Turn

For waits over a few minutes, such as CI, deploys and long builds, start the job, end the turn and let the completion wake you.  This never means asking the owner, or ending with nothing that will wake you: watching your own PR's CI needs no OK (owner, Dec 3, 2026), so start that wait before the turn ends.  Sleeping in a turn burns the time limit without moving the work.  46 turns hit the 900 s ceiling in two days.  Ending the turn is for waits only: never cut a turn short or stop to stay available while work you can still do remains (`fleet-mode`).

## 5. Bounded Tool Output

Read files by range, filter logs with grep or tail and page API results before they reach context.  Never paste whole JSON dumps or full test logs into context.  Output kept small stays out of every later prompt in the thread.

## 6. Memory Is Not a Ledger

Keep your platform's memory file (MEMORY.md on Claude Code) short, and put per-PR "seen" state in a store or a label instead of in memory.  Memory rides every prompt, so ledger entries tax every turn after they are written.  There were 1,165 memory tool calls in two days, and Compiler's MEMORY.md was ~20 KB per prompt.

## 7. Recall at Every Turn

Run one targeted fleet recall search (`recall -- "<topic>"` or MCP `recall_search`) at the start of every turn, before you re-investigate anything, once the configured credential scan gate passes the query (repo `AGENTS.md`, "Fleet Recall At Every Turn").  If the gate is unavailable or flags a suspected secret, refuse the search and report only the affected field and refusal code, never the value.  A prior lesson is cheaper and safer than a fresh investigation of the same ground, and a hit is a lead to check, not an authority.  At the end of a turn, contribute one paragraph only for a durable lesson that is not already there, after the same gate passes the exact paragraph, and add nothing otherwise.

## 8. Right-Size the Model

Choose models as the `fleet-mode` skill says: the most economical model that can do each task very competently, judged by total tokens to finish it.  For automation that usually means cheap non-thinking models for classify and triage, and strong effort for merges, conflicts and real debugging.  Anything that raises spending waits for Jay.  Spend and caps are Monitor's lane, not this skill's.

## Checklist Before Ending an Automated Turn

- Drop any wake that cannot change the verdict, and post none of them as status; never drop a review finding.
- Start long jobs and end the turn instead of polling or sleeping in place, but never end it while work you can do remains.
- Keep tool output, file reads and log pastes bounded to what the verdict needs.
- Post only a real result, decision, approval ask or breakage, in your own words, and make every required post.
- Leave per-PR state in a store or label, and keep the memory file short.
- Check recall was searched this turn, and contribute any durable lesson found.

Source: Oracle's BotFleet waste and fix/perf reports (Sep 30 and Oct 6, 2026), Jay's Oct 30 no-canned-status rule, repo `AGENTS.md` (Working rule 1, One Operator, Fleet Recall At Every Turn) and `docs/FLEET-MODE.md`.
