---
name: pr-sweep
description: Sweep the open PRs across the fleet repos and land them — inventory, plan, one worker per PR on any platform (Claude, Codex, Cursor, Grok, Antigravity, MiniMax, Muse, FX, OpenCode), status computed in code, repair rounds, a deterministic audit, deploy checks and lane retire.  Use when the owner says sweep, land or merge the open PRs, clear the PR backlog, or asks which PRs are stuck.
---

# PR sweep (MC)

> **Runtime (Muse Code).**  Muse Code (`muse` CLI) is the interactive terminal coding agent (`[MC]`).  Notes name `Muse Code`.  Branches `muse-code/`.  New lanes are made with `~/apps/lane new <app> <slug>` at `~/apps/lanes/<Repo>/muse-code-<slug>`, and `AGENT_SEAT=MC` comes from the `muse-seat` wrapper, never from a guess.  Start `muse` inside a lane; `muse -w` appears to make a worktree inside `~/Code/<App>/.muse/worktrees`, so do not use it.  Distinct from **Muse Assist** (`[MA]`, former tag `[MUSE]`), which is the cloud VM batch compute / creative assistant dispatched via Mac/iOS apps.  Project `AGENTS.md` and `CLAUDE.md` load automatically when the workspace is trusted in `~/.config/muse/trust.json`, and the user-level `~/.claude/CLAUDE.md` loads as a fallback.  Skills installed here (`~/.config/muse/skills`) shadow foreign personal skills.  Setup checklist: `docs/MUSE-ONBOARDING.md`.


`pr-sweep` (`scripts/pr-sweep` in AI-Fleet-Coordinator, docs `docs/PR-SWEEP.md`) is the fleet's PR sweep for every platform.  The worker rules have ONE home, `scripts/pr_sweep/rules.md`, and `pr-sweep prompt` prints them filled in for a PR and your seat.  Never retype them into a chat or a script; print them.

## 0. Before you start

- Run it from a fresh checkout of `origin/main`, never from `~/Code`: `d=$(~/apps/lane new AI-Fleet-Coordinator pr-sweep-run) && cd "$d"`, then `PS="$PWD/scripts/pr-sweep"`.
- Every PR checkout, the sweep's and each worker's, is a lane made by `lane new`.  On the server that puts it in the lanes root the environment names in `FLEET_LANES_ROOT`, never a clone in `~/.local/state`, a scratchpad or `/tmp`.
- Coordination follows this repo's `AGENTS.md` and the Fleet-OPS handbook (canonical;  mirrored at `/Users/jay/apps/FLEET-PROTOCOL.md` on the Mac and `$FLEET_CODE_ROOT/AI-Fleet-Coordinator/FLEET-PROTOCOL.md` on Linux), with the claim lifecycle in `docs/protocols/linear-fleet-guide.md`: claim the sweep in Linear (the MCP tool `linear_claim`) and post in its Zulip work topic before you start, and close out there.  The workers never post; the seat that runs the sweep does.
- Your seat comes from `AGENT_SEAT` (see `session-start`).  Every worker the sweep launches inherits it.  `pr-sweep` refuses to run without it.
- The owner rulings the rules carry: merge by default; a hold only for the owner-needed reasons in rule 10; the do-not-automerge and needs-human-merge labels and the CODEOWNERS gate stop only auto-merge; stale Kody reviews may be dismissed under rule 7 (never a human review); a real reply on every thread before it is resolved; no Codex fix requests; merged PRs get a deploy check.  Read them in full with `$PS prompt --common` and `$PS prompt <owner/repo#n> --offline`.

## 1. Look first (read-only)

```bash
$PS inventory --fleet-only      # every open PR of Simple-With-Us (JSON)
$PS plan                        # skip drafts, deferred and fork PRs; stacks kept together; chains per repo
$PS needs-work                  # which PRs need a worker now and why; `fresh` = someone touched it in the last 15 min
$PS status Simple-With-Us/BotFleet#1219   # current facts for named PRs
```

A missing status is exit 69 and is never read as "needs work".

`plan` skips every draft, so look at the drafts yourself:  the inventory marks them `"draft": true`.  Under the owner's Dec 5, 2026 ruling (`AGENTS.md` § Superseded PR closure and draft conversion), mark one ready (`gr_wf_pr_ready`) when all that keeps it a draft is something a merge gate already enforces:  checks still running or failing, a review not given yet, open threads, conflicts, or a test run still to do.  Leave it a draft when it has a compelling reason (the change itself is not written yet, a dependency it must land after, an owner or human do-not-merge hold, a superseded PR awaiting closure), and leave a `fleet-autopush` auto-draft that no seat has committed to since it opened.

## 2. Run the sweep

| Platform | Command |
|---|---|
| Claude Code | Workflow tool with `scripts/pr_sweep/adapters/claude/pr-sweep.workflow.js` (`args.cli` = `$PS`, `args.started` = `date -u +%FT%TZ`) |
| Codex | `$PS run --platform codex --dry-run`, then `--apply --auto-approve` |
| Cursor | `$PS run --platform cursor --apply --auto-approve` |
| Grok (terminal) | `$PS run --platform grok --apply --auto-approve` |
| Antigravity | `$PS run --platform antigravity --apply` |
| MiniMax Code | `$PS run --platform minimax --apply` |
| Muse Code | `$PS run --platform muse --apply` |
| FX | `$PS run --platform fx --apply` |
| OpenCode | `$PS run --platform opencode --apply` |
| Clutch, Grok web, Jet, Z Code | `scripts/pr_sweep/adapters/generic/chat-prompt.md` (paste `$PS prompt <pr>`) |

Always read the `--dry-run` first: it shows each decision and the exact command, and launches nothing.  `--auto-approve` adds the CLI's own auto-approve flags from `platforms.json`; deciding to use it is yours, per run.  One PR: `$PS run --platform codex --apply Simple-With-Us/BotFleet#1219`.  Limit the load with `--max-parallel 2` and `--repos A,B`.

## 3. After the sweep

```bash
$PS audit <owner/repo#n> ... --since <start time>   # force pushes, dismissals, threads closed with no reply, merges with open requests, conflict markers
$PS lanes                                           # your lanes (lane prune); add --apply to remove the merged ones
```

`run --apply` already re-reads every PR from GitHub, retires the worker lane of each merged PR (`lane retire`), audits what it touched and launches one deploy check per repo that merged (`deploy-verify`).  Report what GitHub says now, not what the workers said.  Write every time in the report in America/Chicago, 12-hour with AM or PM and no zone label (GitHub gives UTC, so convert it), and say "not checked" for anything you did not read yourself.

A PR that another open PR totally supersedes is closed, not merged.  Close it yourself only when your seat opened it;  otherwise ask the seat that opened it, and ask Jay if 20 minutes pass with no reply (`AGENTS.md` § Superseded PR closure and draft conversion has the three-agent rule too).

## How it relates to other tools

- `unstick-pr` and `codex-triage`: the by-hand version of one worker's job (diagnose a stuck PR, triage its threads).  Use them for a single PR; a sweep worker applies the same practice under `rules.md`.
- `land-lane`: landing your OWN branch.  A sweep lands other seats' PRs.
- `merge-shepherd` (Mac only;  `com.jay.merge-shepherd`, every 30 minutes, see `MAC-LOCAL-PROCESSES.md`): runs its own `gh pr update-branch` command (the Mac daemon's command, not the seat's route) so bot merges still retrigger verify.  The sweep neither replaces nor calls it.
- `scripts/branch-landed.sh`: the squash-safe "did this branch land?" check; `lane retire` uses the same PR-state evidence.
- `scripts/kody-deferred-sweep.mjs`: ranks deferred Kody issues, not PRs.
- `fleet_facts.github_prs`: the read-only census behind the digest and open loops.  The sweep has its own, because it needs base, head and stack data.
- The GitHub tools: the Fleet Tools relay (`git-relay`, with the MCP wrapper **GR-MCP**, `git-relay mcp`) is the fleet's GitHub route, and the sweep's PR writes go through it under your own seat, with `identity` on every call:  the `gr_*` and `gr_wf_*` tools on the hosted connector or your seat's own stdio adapter, or GR-MCP run as its own stdio server, which serves the same verbs without the `gr_` prefix (`wf_*`, `open_pr`).  Comments, thread replies, resolves, edits, merges and workflow dispatches run as your seat's own GitHub App.  Opening a pull request is the one exception:  `gr_open_pr` runs under the owner's scoped PR-only token, so the pull request is authored as the owner;  if it fails, report the failure and hold, and never open the PR another way.  `mint_token` is deliberately not exposed over MCP, because it returns a raw credential.  The workers' own GitHub route is worker rule 1;  print it with `$PS prompt --common` rather than retyping it.  No seat uses `gh` (owner ruling, December 10, 2026):  when the relay lacks a verb or fails, log the gap in the Fleet GitOPS deficiencies document and hold that step.  Another seat's credential is never borrowed.

## Canon

- The Fleet-OPS handbook (canonical) and its `FLEET-PROTOCOL.md` mirrors;  this repo's `AGENTS.md`, `docs/AUTO-MERGE.md` (merge requirements and the Kody receipt) and `docs/protocols/linear-fleet-guide.md` (Linear and the claim lifecycle)
- `docs/PR-SWEEP.md`, `scripts/pr_sweep/rules.md`, `scripts/pr_sweep/platforms.json`
- `docs/protocols/lane-map.md` (Retiring A Lane)
- Skills: `unstick-pr`, `codex-triage`, `land-lane`, `deploy-verify`, `closeout`
