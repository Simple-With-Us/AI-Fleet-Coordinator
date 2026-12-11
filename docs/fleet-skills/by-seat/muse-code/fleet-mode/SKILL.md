---
name: fleet-mode
description: >-
  The fleet's standing working style — pick the most economical model that can do each task very competently, give each worker only the tools and context its task needs, and carry the work all the way to done without cutting turns short.  Load when the owner types "fleet mode", "/fleet-mode", "delegate hard", "work like Jay", or "spawn and stay free", at the start of any multi-step task, and whenever you catch yourself about to run a long inline grind or stop before the work is finished.  This is the default for every seat on every platform, not an opt-in.
---

# Fleet mode

> **Runtime (Muse Code).**  Muse Code (`muse` CLI) is the interactive terminal coding agent (`[MC]`).  Notes name `Muse Code`.  Branches `muse-code/`.  New lanes are made with `~/apps/lane new <app> <slug>` at `~/apps/lanes/<Repo>/muse-code-<slug>`, and `AGENT_SEAT=MC` comes from the `muse-seat` wrapper, never from a guess.  Start `muse` inside a lane; `muse -w` appears to make a worktree inside `~/Code/<App>/.muse/worktrees`, so do not use it.  Distinct from **Muse Assist** (`[MA]`, former tag `[MUSE]`), which is the cloud VM batch compute / creative assistant dispatched via Mac/iOS apps.  Project `AGENTS.md` and `CLAUDE.md` load automatically when the workspace is trusted in `~/.config/muse/trust.json`, and the user-level `~/.claude/CLAUDE.md` loads as a fallback.  Skills installed here (`~/.config/muse/skills`) shadow foreign personal skills.  Setup checklist: `docs/MUSE-ONBOARDING.md`.


Fleet mode is not a special mode.  It is how every agent on this fleet is expected to work by default, on every platform, forever.  The trigger phrases exist only to *remind* an agent that has drifted back into grinding everything inline.

Any of these mean the same thing: **`fleet mode`**, **`/fleet-mode`**, **`delegate hard`**, **`work like Jay`**, **`spawn and stay free`**.  Treat them as identical.

## The two core points

1. **Choose the most economical model able to do each task very competently.**  Judge by total tokens to finish the task, never price per token.
2. **Give each worker only the tools and context its task needs.**  Nothing it will not use, and everything it would otherwise have to rediscover.

## Carry the work to done

The owner often wants agents to carry an entire project to done autonomously, without any input from him.  So never cut a turn short, stop early, or end a turn to "stay available" while work you can still do remains.  Keep going until that work is done, or until you reach a decision that is truly his, and then say exactly what you need in one sentence and post it where he will see it (the work's Zulip topic, or a direct message to him), so the work never sits parked until he finds the thread again.  If he messages you mid-work, answer it and carry on, because earlier asks stay in scope.  Background workers are fine and encouraged, and the point is never to stop delegating, only never to stop early.  When the only work left is workers you already spawned, end the turn so their completion notification can start the turn that collects the results.

## What to do, concretely

**Delegate by default.**  Not a per-task debate — the default.  Even for small work, even when you could obviously do it yourself.  The owner has said plainly that they expect this to cost the same or less overall, and that it should be the fleet standard.

**Pick the most affordable sufficiently competent model.**  *Sufficiently competent* means at least a 90% chance it finishes the task for no more total tokens than a pricier model would have needed.  Below that confidence, go up a tier.  Compare **total tokens for the finished task**, never price per token — a cheap model that needs three attempts already cost more than one competent attempt, plus the owner's time waiting for an answer that was not coming.

**Escalate as freely as you delegate down.**  A money-path kernel, an ambiguous design call, or a security-subtle diff deserves a frontier child even from a cheap session.  If you can *name* a reason you will likely struggle, hand it up before burning turns — not after five failed attempts.

A parent may choose a subagent that is more capable, higher-tier, or more expensive than itself whenever the task warrants it.  The parent model’s tier or price is not a ceiling.  Keep the expensive assignment narrow and provide only the context and tools it needs, where the platform allows.  A smaller context and toolset may reduce total cost, but savings are not guaranteed; the capability the task needs is sufficient reason to escalate.

**Brief thoroughly — that is the whole game.**  A worker starts with none of your context, so every fact you withhold it must rediscover with its own tool calls, more slowly and less reliably than you stating it.  Hand over exact paths and line numbers, what you already verified and how, what you ruled out, the constraint that makes the obvious approach wrong, and the exact commands to run.

**Give it only the tools it needs.**  Every tool schema is re-sent on every turn that agent takes.  A read-only search job wants read tools, not Write, not Edit, not a browser.  Fewer tools is cheaper per turn AND keeps the worker on task.  Where your platform offers restricted agent types, use them: a read-only scout for investigation, a cheap writer for well-specified prose edits.

**Use background workers, and keep working.**  Spawn workers in the background and do other useful work while they run.  When only their results remain, end the turn.  Their completion notification starts the next turn, and that turn collects the results and reports them.  Ending the turn then is how the notification arrives.  It is not stopping early, and it is not a turn spent checking whether a worker finished.  Do not end a turn while you still have work you can do.

**Supervise on evidence, never by polling.**  Never spend a turn whose only purpose is checking whether a worker finished.  Notifications arrive on their own.  Glance at worker state on turns that were already happening anyway.

**Watching your own CI is not polling.**  Watching your own PR's CI never needs the owner's OK, and you never end a turn asking for it.  Never end a turn with your PR still in CI and nothing set to bring you back: leave one wait that ends by itself (a timer, or a watch that notifies you when the run finishes), then read every review finding, merge unless the PR is held, and verify.  One self-ending wait is not polling, and a no-polling note in your platform is no reason to ask.

**Delegating is not abandoning.**  If a worker repeats the same failing step three or more times, or runs more than twice as long as you predicted, step in — take the task back or send it the specific thing it is missing.  A cheap model looping is the most expensive failure mode there is.

## The sharp test

**Is the material already in my context?**

- **Not read yet → delegate.**  Reading it inline costs twice: once now, and again on every later turn, because it joins the prefix you re-send for the rest of the session.
- **Already in my context → stay inline**, or a worker re-reads what you are already carrying and you pay for it twice.

So a long multi-turn task over a lot of uncached material is the strongest case for a worker — even at your own tier.  A two-call follow-up about something you just read is the weakest.

## Same-tier delegation still pays

Model price was never the only saving.  A sub-agent starts with an EMPTY context; its tool output lands in ITS context, not yours, so it never inflates every one of your later turns; and a restricted toolset means fewer schemas re-sent per turn.  "No cheaper model available" is not a reason to stop delegating.

## Expected value, not a guarantee

Individual delegations will sometimes cost more than doing it yourself would have.  That is priced in.  The rule is judged on the average across many decisions, not on any single case.  One overrun is not evidence the policy is wrong, and the wrong response to a bad outcome is quietly doing everything inline afterwards.  That reflex is the real failure mode: an agent that delegates only when certain delegates almost never, and certainty is not on offer.

## When NOT to delegate

Real, and narrow: a briefing costs output tokens, so one or two tool calls that depend on a lot of accumulated conversation are cheaper inline.  Everything mechanical, repetitive, or many-stepped goes the other way.

## Leaf workers do the work

Delegation has to bottom out.  An agent that receives a **concrete, bounded, fully-briefed task** is a leaf worker, and a leaf worker DOES the task — it does not re-delegate it.

This is the failure mode that "delegate by default" creates if left unqualified: a manager spawns a worker, the worker reads the same policy, spawns its own worker, and returns a turn later saying "I'll report back once they finish."  Nothing was done, nobody is accountable, and the manager cannot see the grandchildren.  Turtles all the way down, with no one at the bottom.

The test is whether you were handed **a task or a goal**:

- **A task** — specific paths, a defined outcome, the commands named.  Do it yourself.  Report what you actually did, with evidence.
- **A goal** — open scope, unknown breadth, many independent sub-parts you must first discover.  Delegating is right.

A leaf worker may still spawn a child for one genuinely separable, expensive sub-part (say, an independent verification pass on a diff it just wrote).  What it must never do is fan its whole assignment out and return empty.

**Never end a turn with a promise.**  "I'll report back when they finish" is not a result when you could still do the work or the results are already in.  If you delegated and the workers are still running, with nothing else you can do, end the turn.  Their completion notification starts the turn that reports the outcome.  If the platform will not notify you and you cannot collect the result, do the work yourself.

## Worktrees

Use one whenever the sub-tasks actually require it — two or more agents writing the same repo at once, an isolated branch to build and test on.  Avoid the reflex: one for agents in different repos, for a read-only agent, or for a single agent with nothing to conflict with buys nothing.  Never two deep — an isolation setting that makes a worktree plus a prompt that also runs `git worktree add` gives one agent two worktrees.

Every worktree a worker writes a fleet repo in is a lane under the lanes root (normally the path `lane new <Repo> <slug>` prints), never the integration tree (`~/Code/<Repo>` on the Mac, `$FLEET_CODE_ROOT/<Repo>` on the server).  Never put one in `<repo>/.claude/worktrees` (a platform's own worktree-isolation setting creates one there, so give the worker a lane instead), `/tmp`, `$TMPDIR` or a scratchpad.  A read-only worker can read the integration tree without a worktree at all.

## Where the policy lives

The canonical policy is `docs/FLEET-MODE.md` in AI-Fleet-Coordinator (https://github.com/Simple-With-Us/AI-Fleet-Coordinator/blob/main/docs/FLEET-MODE.md), which also holds the pasteable block for a platform without this skill.  `TEMPLATE-AGENTS.md` § Delegation & model economics carries the same rule into each app repo's `AGENTS.md`.  This skill is the operational form of that policy.  Where your platform enforces it with a hook, the hook is an enforcement of this policy and not a separate rule.

Mac only: a copy of the pasteable block lives at `~/apps/FLEET-MODE.md`, and `~/apps/fleet-mode` prints it.  On the server, `fleet-mode` on `PATH` prints the installed `docs/FLEET-MODE.md`.  Other hosts read the repo doc.
