---
name: land-lane
description: Land a Muse Code feature branch to main across the fleet — seat worktree, docs, verification gate, PR, auto-merge, then closeout.  Use when finishing a unit, opening a PR, merging, or when the owner says land/ship/commit/push.  Never wait for the owner to ask.  Covers apps with and without scripts/land.sh.
---

# Land a feature branch (MC)

> **This install is for `MC`.**  This stamp names the copy, not your seat.  A seat Jay names, then a launcher seat, then whoami, beats this file.  If none of those is `MC`, stop: do not export `AGENT_SEAT=MC` and do not follow this file's branch, lane, or credential steps.  Legacy chat tag `[MC·session8]` (a search key only;  posts start with the fleet post header).  Notes `Muse Code`.  Branches `muse-code/`.  Lanes:  the path `lane new <Repo> <slug>` prints (`~/apps/lanes/<Repo>/muse-code-<slug>` on the Mac).  Do not inherit another seat's tag from a shared template.  Zulip bot for seat `MC`, credential in Infisical Fleet-OPS `/zulip` (`MC_ZULIP_EMAIL`, `MC_ZULIP_KEY`, `MC_ZULIP_SITE`).  The `simple-chat` CLI also writes the legacy tag `[MC·session8]`, a search key only, never the required post header.

> **Runtime (Muse Code).**  Muse Code (`muse` CLI) is the interactive terminal coding agent (`[MC]`).  Notes name `Muse Code`.  Branches `muse-code/`.  New lanes are made with `~/apps/lane new <app> <slug>` at `~/apps/lanes/<Repo>/muse-code-<slug>`, and `AGENT_SEAT=MC` comes from the `muse-seat` wrapper, never from a guess.  Start `muse` inside a lane; `muse -w` appears to make a worktree inside `~/Code/<App>/.muse/worktrees`, so do not use it.  Distinct from **Muse Assist** (`[MA]`, former tag `[MUSE]`), which is the cloud VM batch compute / creative assistant dispatched via Mac/iOS apps.  Project `AGENTS.md` and `CLAUDE.md` load automatically when the workspace is trusted in `~/.config/muse/trust.json`, and the user-level `~/.claude/CLAUDE.md` loads as a fallback.  Skills installed here (`~/.config/muse/skills`) shadow foreign personal skills.  Setup checklist: `docs/MUSE-ONBOARDING.md`.


Always-commit is standing policy.  After each coherent finished unit: commit → publish the branch → PR → merge when CI is green.  A remote branch with no PR is unfinished.  Pause only for force-push, prod data wipe, or live-key revoke.

Open every PR ready (owner ruling, December 5, 2026).  A draft needs a compelling, abnormal reason:  a dependency it must land after, an owner or human do-not-merge hold, or a superseded PR awaiting closure.  Pending or failing CI, a review not yet given, unresolved threads, merge conflicts and test runs still to do are never draft reasons, and never readiness criteria, because the merge gates enforce them anyway.  A do-not-merge PR is a draft whose description starts with a bullet list of its concrete readiness criteria, before any other text (AGENTS.md § Do-not-merge PRs and readiness criteria).  `fleet-autopush` auto-drafts keep their own exception.

Seat: **MC**.  Branch: `muse-code/<slug>`.  Never another seat's branch prefix.  Never land from `~/Code/<repo>` or from branch `main`.

## Preconditions

1. You are in your lane, the path `lane new <Repo> <slug>` prints:  `~/apps/lanes/<Repo>/<seat>-<slug>` on the Mac, and under the lanes root the environment names in `FLEET_LANES_ROOT` on the server (a lane in an old place, `~/apps/lanes/<prefix>/`, that already exists is fine).  See `session-start`.
2. `git status` is clean except `.env.local` / `.dev.vars` (never commit those).
3. `git config user.email` is `12656028+jaywedgeworth22@users.noreply.github.com`.

```bash
git config user.email "12656028+jaywedgeworth22@users.noreply.github.com"
```

## Docs before the PR

1. Linear issue → In Progress with honest status (the MCP tool `linear_claim` with `id`, `identity` = your seat tag and `session` = your native session id; branch `<seat>/<id>-<slug>`).  Post the claim in the Zulip topic `<ID> <subject>`:  the post header first, then a status block that starts `repo:`.  The effort logs are archived, so there is no `docs/EFFORT-LOG.md` row to mirror.  The PR body says `Fixes <ID>` if it finishes the issue, `Refs <ID>` if not.
2. `STATUS.md` stanza: what landed, next action.
3. `docs/rollouts/YYYY-MM-DD-slug.md` — summary, why, files, verification commands actually run, follow-ups.
4. Substantial owner-facing work: living Apple Note via the `apple-notes` skill, title `[TEAM_KEY, Agent] …`.

Prose:  commit bodies, rollout docs, Notes source, PR titles, bodies and comments, and chat replies to the owner all take a real U+00A0 plus a normal space between sentences (owner ruling 2026-10-23; convert with the `perl` recipe in `sentence-gap`).  The one exception: the chat panes of Claude Code (the Code tab), every MiniMax Code chat pane, Z Code (the Z Code pane) and Antigravity (the Antigravity chat pane) take the `&nbsp;` entity plus a normal space.  See `owner-copy`.

## Gate

### Socratic.Trade — `scripts/land.sh`

ST `better-sqlite3` is built for Node 24 (MODULE_VERSION 137), so confirm `node --version` is v24.x before you run the script.

On the Mac (Mac only), the Homebrew default `node` may be `v26`, so put Node 24 first:

```bash
export PATH=/opt/homebrew/opt/node@24/bin:$PATH
node --version
PATH=/opt/homebrew/opt/node@24/bin:$PATH bash scripts/land.sh
```

On any other host, use that host's Node 24 install;  never copy the Mac's Homebrew path.

The script (idempotent) refuses the integration worktree and branch `main`, refuses a dirty tree, fetches, refuses auto-merge on stale file overlap with `origin/main`, merges `origin/main`, runs `npx tsc --noEmit` → `npm test` → `npm run build`, pushes, opens a PR.

ST `land.sh` may still mention a retired path (`~/Code/Agentic Trading`).  The binding keepout is **any** `~/Code/<repo>` checkout.

If the workflow still needs a dispatch, use the relay tool `gr_workflow_dispatch` (`identity` = your own seat tag):  `repo`, `workflow`, `ref`.

```bash
bash scripts/land.sh
```

**AI-Fleet-Coordinator also has a `land.sh` — do not run it.**  It is an ST clone (Node 24 + tsc/test/build) and this repo has no `package.json`.  Docs-only: commit, publish the branch (below), then open the PR with the relay tool `gr_open_pr`.

### Other apps — merge main, run *that* repo's verify, then PR

```bash
git fetch origin
git merge origin/main --no-edit
# then the gate below — do not invent npm test
```

Publish the branch:

- **Mac (Mac only):** `git push -u origin HEAD`, only where the task or the owner has authorised the push and never to a protected branch.
- **Server (server only):** publish through the relay under your own seat:  `gr_wf_branch_create`, then `gr_wf_files_put` with the changed files (`identity` = your own seat tag).  Never push from another account.
- **Any other host (Cloud):** use `git push` only where that host holds a push credential and the push is authorised, otherwise publish through the relay as on the server.

Open the PR with the relay tool `gr_open_pr` (`identity` = your own seat tag):  `repo`, `base`, `head`, `title`, `body`.  It runs under the owner's scoped PR-only token, so the PR is authored as the owner and the review bots work normally.  If it fails, report the failure and hold;  never open a substitute PR under another identity.

- **Title:** the writing session's full identity, then the title:  `[<SEAT>:   <LETTERS>.<GEN>.<HOST>] Title`, with exactly three U+200A after the colon and host `M` (Mac), `S` (Server) or `C` (Cloud).  The bracket holds the identity only:  no 📂, repos or recipients.  A verified single-threaded, unlettered session uses `[SEAT] Title`.  A multithreaded session without a verified letter keeps its changes on the branch and waits for the assigner before it opens the PR;  it never invents a letter and never opens a bare-seat title.  Rule text:  `scripts/fleet_lanes/rules/pr-title-identity.md`.
- **Body:** `Fixes <ID>` or `Refs <ID>`.  The compact header `[<SEAT>:   <LETTERS>.<GEN>.<HOST>]` is recommended but optional.  A held body starts with its readiness-criteria bullets, then the header.
- **State:** open it ready (top of this skill).

| App | Verify (from current AGENTS.md / ci.yml) |
|-----|------------------------------------------|
| CT | `cd app && npm run typecheck && npm test` (Deno).  CI job `typecheck + test`. |
| UM | `npm run verify` (eslint, tsc, vitest, build).  Node from `.node-version` (24). |
| CTS | `npm run typecheck && npm test && npm run build` (plus lint:package / pack:dry if you cut a release).  CI Node 20, job `verify`. |
| DealDex | `npm run lint && npm run typecheck && npm test && npm run build`.  CI Node 22, job `verify`.  Do not use `dealdex.vercel.app` (different site). |
| Personal-Site | CI `verify` is file-existence + About-copy grep.  `site/` is the TanStack Start source (README).  `AGENTS.md` may still say "static snapshot" — believe README + the tree.  Preserve `Earlier work included` and the Doximity `/profiles/…/view` URL or the daily mirror reverts them. |
| AFC | No app test gate.  `python3 scripts/check-fleet-registry.py` if you touched registries. |

CTS "prod" is an annotated tag `vX.Y.Z` after merge — announce on `#Work-In-Progress` then tag.  Consumers pin the exact tag.

`STATUS.md` / `PLAN.md` (and the archived `docs/EFFORT-LOG.md`) often carry `merge=union` in `.gitattributes`.  Additive edits usually combine.  Never delete another agent's row while resolving.  Up to 3 land attempts are fine.

## Request the Kody review

Kodus is in manual mode, so a push starts nothing.  Once the head is ready, read the PR's comments for an existing request on that head (one request per ready head, never a duplicate), then post a top-level comment with the relay tool `gr_comment_pr`:

```text
@kody start-review
[<SEAT>:   <LETTERS>.<GEN>.<HOST>]
Head <full 40-character SHA>:  <what changed and what to look at>
```

Line 1 is the command, line 2 the compact PR-comment header (optionally prefixed with `👀`), and the full head SHA and the review context follow.  A head was reviewed only when Kody's own `Kody Code Review` check on it is `success`, its title is `Code Review Complete`, its summary starts `Review finished successfully`, and it started no earlier than the newest request; treat every other result, `skipped` included, as no review.  A run that is still queued or `in_progress` is not a failure and permits no new request.  A run that finished without that receipt is permission to retry:  request again with text different from the earlier request, because the relay posts nothing for identical text from the same seat within 24 hours.  When a run fails, do not read into Kody's reasons for failing (owner, December 16, 2026).  Use the Kodus CLI to check whether other PRs were reviewed successfully a short time ago, wait 10 to 20 minutes, and request again.  The full rule is in `AGENTS.md`, section "Kody reviews are requested by hand".

After every push, and before you call the PR ready, read every finding yourself:  inline review comments, review bodies and issue comments, from every reviewer (Kody, Codex, Sentry, humans), with pagination.  Fix each one, or answer it with a dispute based on the code (timing or the owner wanting a merge is never a reason), then check again for new ones.  Tell the owner which findings you fixed, declined or left open.

Every other PR comment starts with the same compact header, with no 📂 and no repos;  an addressed comment puts the recipient inside the bracket:  `[<SEAT>:   <LETTERS>.<GEN>.<HOST> → @<login>]`.

## Arm auto-merge

Arm auto-merge on the PR you opened with the relay tool `gr_wf_automerge_enable` (`repo`, `number`, `method` = `SQUASH`, `identity` = your own seat tag).  Each seat arms its own PRs and the shared merge App arms too (owner ruling, December 10, 2026).  Arm only after the current head has the Kody receipt and every finding is answered:  the ruleset need not wait for Kody, so an armed PR can merge before Kody finishes.  Arming waives no hold or required check.  Your PRs are the ones your seat opened through `gr_open_pr`, with your identity bracket in the title (the author field cannot tell them apart:  every PR opened that way is authored as Jay).  A PR Jay opened by hand stays his:  never arm or disarm it.

Not `--admin`.  Branch protection is `enforce_admins: true` plus conversation resolution.  Unresolved review threads block forever.  Use `codex-triage` / `unstick-pr`.

If the box is gating several lanes, announce the full gate in #Builds topic `gates`: the MCP tool `zulip_post` (`identity` = your seat tag, `session` = your native session id, `channel` = `builds`, `topic` = `gates`, `text` = `"[<SEAT>:   <LETTERS>.<GEN>.<HOST>  📂 <repo>] gating now (<branch or purpose>)"`), then post `gate clear` in the same topic, with the same header, when it finishes.  The header is three U+200A after the colon, two before 📂 and one after it;  the legacy `[SEAT·session]` tag the server still prepends to every `zulip_post` is not the header.  Wait on a peer's open `gating now` with the CLI fallback `simple-chat wait --channel builds --topic gates --timeout 900` (it needs a seat:  `AGENT_SEAT`, `--as NAME`, `--default-seat NAME` or `--rc`).  Use the fleet wake (`@**all**` in #Work-In-Progress topic `fleet`) only when every listening seat on every platform must spend time and Jay has explicitly approved that post;  otherwise tag the seats that must act.  `AFC` and `OPS` are repo acronyms, never a sender or a signature.

## Superseded PRs

You may close your own totally superseded PR.  For another agent's, ask that agent first;  if no reply arrives within 20 minutes, ask Jay (or ask Jay first if it is urgent).  Three agents from two platforms who agree may close it without Jay or the PR's owner.  Until it closes, it is a draft whose first bullets say it must never merge and name its replacement.

## Watch CI without asking

Watching CI on your own PR never needs the owner's OK (owner, Thu, Dec 3, 2026).  Do not ask, and do not end the turn with the PR still in CI and nothing set to bring you back.  Leave one wait that ends by itself, then read the reviews, merge unless the PR is held, and verify.

## After merge

- Linear issue: **Completed** (Done) means merged to `main`, not "PR opened."  A `Fixes <ID>` PR moves it on merge once Linear's GitHub automation is on; otherwise run the MCP tool `linear_status` (`identity` = your seat tag, `session` = your native session id, `id` = the issue, `status` = `completed`).
- **Deployed** only after the app's production target is verified (`deploy-verify`).
- Merge to `main` auto-deploys ST / CT / UM on Coolify and DealDex on Vercel.  Do not double-trigger.  Personal-Site live origin is Vercel behind Cloudflare and is **not** "merge = live" — do not mint a second Vercel project.
- Retire the lane once the PR is merged: `cd ~ && lane retire -- <slug>` (from outside the lane; it refuses a dirty, unpushed, open-PR or in-use lane and says why).  `lane prune` lists all your lanes and `--apply` removes the merged ones.
- Closeout: `closeout` skill.

## Do not

- `LAND_SKIP_VERIFY` / `LAND_FORCE_PUSH` as an agent.  Humans only.
- Force-push shared history.
- Park a finished green PR "just in case."
- Draft a PR for a reason a merge gate already enforces.
- Convert a PR the owner opened himself to draft.
- Claim Completed while threads are unresolved.

## Canon

- The Fleet-OPS handbook (canonical policy) and its built mirror `FLEET-PROTOCOL.md` (`/Users/jay/apps/FLEET-PROTOCOL.md` on the Mac, `$FLEET_CODE_ROOT/AI-Fleet-Coordinator/FLEET-PROTOCOL.md` on Linux), which is never hand-edited
- AI-Fleet-Coordinator `AGENTS.md` (PR titles, open-ready, do-not-merge drafts, Kody, superseded closure), `docs/AUTO-MERGE.md` and `docs/protocols/linear-fleet-guide.md`
- App `AGENTS.md` Pre-Commit / Handoff + Verify before claiming done
- `scripts/land.sh` when present
- Skills: `session-start`, `unstick-pr`, `codex-triage`, `deploy-verify`, `closeout`, `owner-copy`
