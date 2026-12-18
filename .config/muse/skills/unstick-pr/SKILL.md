---
name: unstick-pr
description: >-
  Diagnose and repair a PR that will not merge — phantom vs real conflicts, a missing Kody receipt, open review findings and threads, stale change requests, drafts and holds, CI dispatch misses, required-check failures, and known flakes.  Use when mergeable is false, auto-merge sits idle, GitHub says CONFLICTING/BLOCKED/DIRTY, or your own or a peer's PR is green but stuck.
---

# Unstick a Blocked PR

> **This install is for `MC`.**  This stamp names the copy, not your seat.  A seat Jay names, then a launcher seat, then whoami, beats this file.  If none of those is `MC`, stop: do not export `AGENT_SEAT=MC` and do not follow this file's branch, lane, or credential steps.  Legacy chat tag `[MC·session8]` (a search key only;  posts start with the fleet post header).  Notes `Muse Code`.  Branches `muse-code/`.  Lanes:  the path `lane new <Repo> <slug>` prints (`~/apps/lanes/<Repo>/muse-code-<slug>` on the Mac).  Do not inherit another seat's tag from a shared template.  Zulip bot for seat `MC`, credential in Infisical Fleet-OPS `/zulip` (`MC_ZULIP_EMAIL`, `MC_ZULIP_KEY`, `MC_ZULIP_SITE`).  The `simple-chat` CLI also writes the legacy tag `[MC·session8]`, a search key only, never the required post header.

> **Runtime (Muse Code).**  Muse Code (`muse` CLI) is the interactive terminal coding agent (`[MC]`).  Notes name `Muse Code`.  Branches `muse-code/`.  New lanes are made with `~/apps/lane new <app> <slug>` at `~/apps/lanes/<Repo>/muse-code-<slug>`, and `AGENT_SEAT=MC` comes from the `muse-seat` wrapper, never from a guess.  Start `muse` inside a lane; `muse -w` appears to make a worktree inside `~/Code/<App>/.muse/worktrees`, so do not use it.  Distinct from **Muse Assist** (`[MA]`, former tag `[MUSE]`), which is the cloud VM batch compute / creative assistant dispatched via Mac/iOS apps.  Project `AGENTS.md` and `CLAUDE.md` load automatically when the workspace is trusted in `~/.config/muse/trust.json`, and the user-level `~/.claude/CLAUDE.md` loads as a fallback.  Skills installed here (`~/.config/muse/skills`) shadow foreign personal skills.  Setup checklist: `docs/MUSE-ONBOARDING.md`.


Works in every fleet repo.  Substitute owner/repo from the lane's git remote.  Every fleet-tool call below carries `identity` (your own seat), reads included.  Check each cause before you name it, and if you did not check, say "not checked" (repo `AGENTS.md`, Working rule 2).

## 1. Snapshot

Read the PR with the relay tool `gr_wf_pr_get` (`repo`, `number`, `identity`): it returns state, mergeable, mergeStateStatus, autoMergeRequest, statusCheckRollup and url.

Note `mergeable` and `mergeStateStatus`.  Continue if OPEN and not cleanly mergeable, or if auto-merge is null (section 3 says when a null is normal).

## 2. Classify

### A) CONFLICTING or DIRTY

Distinguish phantom vs real with the **2-argument** `git merge-tree`.  The old 3-argument form always exits 0.

```bash
git fetch origin
git merge-tree --write-tree origin/main origin/<branch>
```

- Exit 0 = **PHANTOM**.  GitHub's mergeability cache stuck (common under concurrent push bursts).
- Exit 1 with conflict markers = **REAL**.

**Phantom fix:** merge `origin/main` into the branch in your lane and publish a fresh head SHA as a merge commit with two parents (the old head and main).  Never rebase or force-push.

Where your lane has a push route and the task authorises the push:

```bash
cd "$(~/apps/lane path <app> <slug>)"   # your lane; never ~/Code/<repo>
git fetch origin
git merge origin/main --no-edit
git push origin muse-code/<id>-<slug>
```

Where the lane has no push route (the server; this is host practice, not an owner ruling), publish through the relay instead:

- `gr_wf_update_branch` (`repo`, `number`, `expected_head_sha`, `identity`) merges the base into the PR branch on GitHub, fenced on the head you read.
- If that verb is not enabled, create the merged tree and a commit whose `parents` are the old head and the main SHA (`gr_wf_git_tree_create`, then `gr_wf_git_commit_create`), and move the branch with `gr_wf_branch_update`, fenced on the old head.  A relay write of a single-parent commit can leave the PR DIRTY.
- A `gr_wf_*` verb marked "Inactive candidate" works only where the relay has enabled workflow verbs.  A refusal is a route gap to report, never a reason to borrow another seat's or the owner's credential.

GitHub recomputes in ~20–60s and re-dispatches CI.  If several PRs are stuck, publish one at a time, ~10–15s apart.

**Real conflict:** merge `origin/main` by hand in the lane.  Some repos give `STATUS.md`, `PLAN.md` and the archived `docs/EFFORT-LOG.md` the `merge=union` driver (the Socratic Trade repo does; AI-Fleet-Coordinator has no `.gitattributes`), so additive prose combines there; read the repo's `.gitattributes` before relying on it.  Never delete another agent's row.  If code intent is unclear, abort and escalate with a Linear comment + `#Work-In-Progress`.

### B) BLOCKED, Checks Green

Check these causes in order and fix the first one that holds (`docs/AUTO-MERGE.md` has the gate contract):

1. **No Kody receipt on this head.**  Kody reviews only on request.  Read `gr_wf_checks` on the full head SHA: a review counts only when the `Kody Code Review` check is `success`, titled `Code Review Complete`, with a summary starting `Review finished successfully`, and started no earlier than the newest request.  If there is none, request one as `AGENTS.md` "Kody reviews are requested by hand" says (`@kody start-review` on line 1, the compact header on line 2, the full head SHA after), once per ready head.  A queued or running Kody run permits no new request; a finished run without the receipt permits a retry with different text.  When a run fails, do not read into Kody's reasons for failing (owner, December 16, 2026).  Use the Kodus CLI to check whether other PRs were reviewed successfully a short time ago, wait 10 to 20 minutes, and request again.
2. **Open findings or unresolved threads.**  The org and repo rulesets require every review thread resolved (`required_review_thread_resolution`; read them with `gr_wf_branch_rules`).  Read every finding yourself, paginated: inline comments, review bodies and issue comments, from every reviewer.  Fix each one or reply with a code-based reason, then resolve; never resolve a thread without a reply.  Use `codex-triage` (all review bots, not only Codex).
3. **A stale CHANGES_REQUESTED.**  Address every point and ask for a re-review.  Dismiss only a stale `kody-ai[bot]` review, and only as pr-sweep rule 7 (`scripts/pr_sweep/rules.md`) allows; never dismiss a human's.
4. **Draft.**  Open PRs are ready unless there is a compelling, abnormal reason: a dependency it must land after, an owner or human do-not-merge hold, or a superseded PR awaiting closure.  A check, review, conflict or test run still to do is never a reason (`AGENTS.md`, owner ruling Dec 5, 2026).  A `fleet-autopush` auto-draft with no seat commit since it opened stays a draft.  With no such reason, mark it ready with `gr_wf_pr_ready`.
5. **A hold.**  `do-not-merge`, or a do-not-merge title or description, is a true hold: the PR stays a draft and does not merge, and you work its readiness criteria.  An author's request to hold its own PR for human approval holds it only with a good reason (owner, December 16, 2026); a review bot's "Human approval required" is not a reason, and an ask that only repeats it does not hold.  `do-not-automerge` (or `do-not-auto-merge`) and `needs-human-merge` stop only auto-merge: when pr-sweep rule 10 finds no reason to hold, CI is green, every thread is resolved and the branch is up to date, merge directly with `gr_wf_merge_guarded` (squash, `expected_head_sha` = the full head SHA), as pr-sweep rule 11 says.  Never remove a hold (label, title or description) you did not set.
6. **CODEOWNERS.**  A PR that touches CODEOWNERS-guarded paths is not auto-merged, and one that changes the merge-safety controls themselves (CODEOWNERS, branch protection, the merge-gate and auto-merge workflows) is the owner's decision (pr-sweep rule 10(c)).
7. **An extra approval for unattributed changes.**  The org and repo rulesets set `require_extra_approval_for_unattributed_changes`, so after a seat-App or autofix push the PR can wait on one more approval.  On a repo that calls the shared armer, the merge service App submits that approval on the exact head once the armer's gates pass (`docs/AUTO-MERGE.md`, "Rules that do not move"); otherwise name the missing approval as the blocker.

Re-check with the relay tool `gr_wf_pr_get` after.

### C) Required Check FAILURE

Do not guess.  Open the failing job.

- First-time flake on a known-flaky e2e job: rerun the failed jobs with the relay tool `gr_wf_run_rerun` (`repo`, `run_id`, `identity`) **once**.  A second identical failure is real.
- ST Playwright `smoke` (`test/e2e/dashboard-smoke.spec.ts`) has a documented flake class: `docs/rollouts/2026-06-22-e2e-smoke-auth-fix.md` in the Socratic Trade repo.
- Money-path / typecheck / gitleaks failures are real until proven otherwise.

Fleet CI runs on the Coolify self-hosted runners, except iOS ship (GitHub-hosted `macos-latest`); the `runs-on` labels in `.github/workflows/` show which, and never copy runner hostnames or labels into public skill text.  Local Mac self-hosted runners are permanently banned (`AGENTS.md`, "CI runners"): never start or "fix" one.  iOS ship (Compiler / `GB-COMPILER`) never runs from a local machine, and never force a ship past its gate.  DealDex's hosted Actions ship stays — do not disable it.

### D) No CI on This Head SHA

Same class as phantom.  Publish a fresh head as in A.

## 3. Re-Arm Auto-Merge

A repo that calls the shared auto-merge armer (`docs/AUTO-MERGE.md`; read the repo's caller workflow) arms only after the gates its caller configures pass on the exact head, and disarms when one fails.  Every caller blocks on its hold labels (the `hold_labels` input, default `do-not-automerge,needs-human-merge`) and on a Kody or autofix run in flight.  The caller also picks one review gate: the default `require_current_approval: true` (the fleet reviewer's latest decisive review on the current head is APPROVED); `review_gate: effective` with `require_current_approval: false` (the Kody receipt on the exact head, a fleet-reviewer review record on that head, no outstanding CHANGES_REQUESTED, every thread resolved and no review request newer than the receipt); or no review gate (`require_current_approval: false` with `review_gate` unset).  A null `autoMergeRequest` while one of those gates is open is the armer working, not a stuck PR: clear the gate (section 2) rather than arming over it.

Arm auto-merge with the relay tool `gr_wf_automerge_enable` (`repo`, `number`, `method` = `SQUASH`, `identity`), then confirm `autoMergeRequest` with the relay tool `gr_wf_pr_get`.  A seat arms the PRs it opens under its own identity, and the shared armer arms too (owner ruling, December 10, 2026);  arm only after the current head has the Kody receipt and every finding is answered, because the ruleset need not wait for Kody.  Your PRs are the ones your seat opened through `gr_open_pr`, with your identity bracket in the title;  a PR Jay opened by hand stays his:  never arm or disarm it.

`autoMergeRequest` must be an object, not `null`.  Not `--admin`.

GitHub goes through the Fleet Tools relay under your own seat, with `identity` on every call: the hosted `gr_*` and `gr_wf_*` tools, GR-MCP (`git-relay mcp`, the same verbs named `wf_*`), or `simple-git`.  Comments, thread replies, resolves, merges and workflow dispatches run as your seat's own GitHub App.  Only `gr_open_pr` runs under the owner's scoped PR-only token, and if it fails, report the failure and hold rather than opening a substitute PR.  No seat uses `gh` (owner ruling, December 10, 2026):  when the relay lacks a verb or fails, log the gap in the Fleet GitOPS deficiencies document and hold that step.  Another seat's credential is never borrowed.

## 4. If It Still Hangs

Repeat `1–3`.  Comment on the matching Linear issue (the MCP tool `linear_comment`, with `id`, `body`, `identity` and `session`), starting with your post header (`AGENTS.md`, "Fleet post headers").  If the fix needs the owner's decision, say exactly what you need in one sentence where he will see it (the work's Zulip topic), and keep any other work moving.  Do not force-merge, do not disable protection, do not resolve threads without a reply.

## 5. Carry It to Done

- After every push, read every finding again and fix or answer each one before you call the PR ready.
- Watching your own PR's CI never needs the owner's OK: leave one wait that ends by itself, then read the reviews, merge unless held, and verify the deploy (`deploy-verify`).
- Tell the owner which findings you fixed, declined or left open.

## Canon

- Repo `AGENTS.md`: Working rules, Kody reviews, draft rules, CI runners
- `docs/AUTO-MERGE.md`: merge gates and the shared armer
- `docs/protocols/linear-fleet-guide.md`: Linear claims, comments and closeout
- Fleet-OPS handbook (canonical for the fleet tools); its built mirror is `FLEET-PROTOCOL.md` (`/Users/jay/apps/FLEET-PROTOCOL.md` on the Mac, `$FLEET_CODE_ROOT/AI-Fleet-Coordinator/FLEET-PROTOCOL.md` on Linux)
- Skills: `codex-triage`, `land-lane`, `pr-sweep`, `deploy-verify`
- ST flake origin: `docs/rollouts/2026-06-22-e2e-smoke-auth-fix.md` (Socratic Trade repo)
