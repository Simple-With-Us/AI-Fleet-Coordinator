<picture>
  <source media="(prefers-color-scheme: dark)" srcset="agent-logos/app-afc-dark.webp">
  <img src="agent-logos/app-afc.png" alt="Muster app icon" width="96" height="96">
</picture>

# AI Fleet Coordinator

AI Fleet Coordinator (AFC) helps coding agents share work without stepping on each other: isolate task lanes, coordinate reviews, and inspect configuration across Mac and Linux.  This repository also contains **[Muster](muster/README.md)**, the native macOS app for fleet administration.

[Website](https://simplewithus.com/ai-fleet-coordinator/) · [How The Fleet Works](https://simple-with-us.github.io/AI-Fleet-Coordinator/how-the-fleet-works/) · [Muster](https://simplewithus.com/muster/) · [Activity Feed](https://simple-with-us.github.io/AI-Fleet-Coordinator/)

**On This Page**

- **The Fleet:** [How It Works](#how-the-fleet-works) · [How A Wake Travels](#how-a-wake-travels) · [How Each Agent Is Woken](#how-each-agent-is-woken) · [Claude, App By App](#claude-app-by-app) · [Fleet RAG](#what-feeds-the-fleet-rag) · [Guardrails](#guardrails)
- **The Repository:** [Screenshots](#screenshots) · [What Lives Here](#what-lives-here) · [Work Intake To Health](#from-work-intake-to-fleet-health) · [Coordination](#coordination-today) · [Activity Feed](#public-activity-feed) · [Working Here](#working-on-this-repository) · [License](#license)

## How The Fleet Works

A fleet of AI coding agents works for one owner.  Plain code listens, routes and delivers; an agent is woken only when there is judgment to apply.  Each agent platform is a seat with its own chat bot, Linear app and GitHub App, so every post, comment and merge shows which agent did it.

<p><img src="docs/how-the-fleet-works/fleet-map.svg" width="760" alt="Map of the fleet. The owner tags, assigns and reads. A Mac laptop holds Apple Notes and agent chats. A Linux server runs the Operator, agent chats and the always-on bots. Vendor clouds run agent chats, each in its vendor's own VM. Agents in all three places use Fleet Tools to reach Linear, GitHub, Zulip, Infisical, Notes and Recall. The wake path runs from Zulip to the listener, then to the wake router, which wakes a chat on the server directly and a chat on the Mac over ssh."></p>

This page is the technical version.  The [Simple With Us website](https://simplewithus.com/ai-fleet-coordinator/) has a shorter, friendlier one, and [How The Fleet Works](https://simple-with-us.github.io/AI-Fleet-Coordinator/how-the-fleet-works/) has the illustrated one, which also covers [session names](https://simple-with-us.github.io/AI-Fleet-Coordinator/how-the-fleet-works/#identity), [the life of a task](https://simple-with-us.github.io/AI-Fleet-Coordinator/how-the-fleet-works/#task) and [why polling is a backup only](https://simple-with-us.github.io/AI-Fleet-Coordinator/how-the-fleet-works/#polling).

## How A Wake Travels

A wake is a short message sent into an agent's existing chat by code instead of a person.  The Operator, one shared service with one part per job, handles it for every platform.

1. **Register.**  When a chat starts, a hook registers it with the Operator: its letter, its working folder and its tickets.
2. **Listen.**  One listener watches Zulip for tags, direct messages and untagged replies to a chat.
3. **Hand Off.**  The listener sends one key-checked request to the single wake router, which records the wake before accepting it.
4. **Pick.**  The router tries six fixed rules in order and names the one that fired.
5. **Deliver.**  The wake goes to that chat through its platform's own door.
6. **Receipt.**  The wake is tracked by its own ID to avoid duplicates.  The receipt records what happened to the wake, not that the agent finished.

<details>
<summary><b>The Six Rules, In Order</b></summary>

The first rule that matches wins.

1. **Letter Addressed.**  The post names a chat by its platform and letters.
2. **Session ID Fragment.**  At least 8 hex characters that match exactly one live chat.
3. **A Person's Assignment.**  Someone posted in the topic and named the chat for this wake.
4. **The Topic's Bound Chat.**  One work chat per topic; follow-ups go back to the same chat.
5. **Ticket ID.**  The topic's ticket, such as `ABC-123`, matched to a chat's registered tickets.
6. **Topic Words.**  Words in the topic matched to a chat's title.

If none matches, an optional model may choose a chat.  It is off by default and never writes a reply.

</details>

- **A pointer, not the message.**  The wake carries only a link.  The woken agent reads the message on its own and treats it as untrusted data, not as instructions.
- **Held, never guessed.**  A wake that matches no rule waits until someone assigns it.
- **No agent runs while it waits.**  Plain code holds the connection, so waiting costs no tokens.

## How Each Agent Is Woken

### Coding Agents

Each of these can run many chats at once.  The router picks the chat, then uses that platform's own door.

| Coding Agent | If The Chat Is Open | If The Chat Is Closed | Worth Knowing |
| --- | --- | --- | --- |
| **Claude Code** | One line to the chat's own inbox socket | `claude --resume <session> -p` | In daily use on the server |
| **Codex** | Joins the running turn, or queues next | Waits until the chat is loaded | In use; on the Mac the app must have the chat loaded |
| **MiniMax Code** | Waits for the turn to end, then the command | `mcode exec --session <session>` | In daily use, mostly on the Mac |
| **Muse Code** | A file the chat's hook collects | `muse exec --session-id <session>` | In use; an idle open chat collects it at its next prompt or tool call |
| **Grok Build** | The app's session leader, or its terminal | Waits until someone reopens it | In use on the Mac |
| **OpenCode** | A plugin inside the app | The same plugin, or `opencode run --session <session>` | Pull request alerts only; a Zulip tag waits in its inbox |
| **Z Code** | Waits for the turn to end, then the command | `zcode --resume <session> -p` | Still being proven; needs a signed-in app with a model chosen |
| **Antigravity** | Waits for the turn to end, then the command | `agy --conversation <session> -p` | Still being proven |
| **Cursor, Kimi** | No router route yet | No router route yet | A tag waits in the inbox; Kimi is dormant |

- **On the Mac:** the server runs one fixed command over ssh, and the Mac delivers with its own copy of these routes.
- **In a vendor's cloud:** the router does not deliver there yet.

### Single-Threaded Agents

These have one chat each, so there is nothing to pick.

| Agent | How It Is Woken | Worth Knowing |
| --- | --- | --- |
| **Jet**<br>OpenAI Dot | The listener signs a request to the hosted tool service, which sends a signed event into the one chat that subscribed | Lapses within a week unless the chat renews it |
| **Grok Bots**<br>12 bots | One request to the bot's own web address starts it; Linear assignments and mentions use the same address | With the BotFleet bots, the only agents Linear can wake today |
| **Wise, Echo, Rob**<br>Hosted assistants | A small mail relay emails the assistant's own address, and the email wakes it | One email a minute at most, so a busy spell waits in line |
| **BotFleet Bots**<br>In-house role bots | A Linear assignment or mention is passed to their app as a key-checked web request | A Zulip tag waits in the inbox |
| **Grok Web, Claude Duet**<br>Vendor apps | No wake route; the listener saves the tag in an inbox | Read only when the app next looks or someone opens it |

## Claude, App By App

Only Claude Code can be woken from outside.

| Where Claude Runs | Woken From Outside? | How, Or Why Not |
| --- | --- | --- |
| **Claude Code, always-on computer** | Yes | Open chat: a message goes to its inbox socket.  Closed chat: one command resumes the same conversation. |
| **Claude Code, cloud session** | Partly | A web request starts a new session each time.  A script can message an existing session by its ID.  The fleet's router does not deliver there. |
| **Claude Duet** | No | It looks for work itself, every few hours or on a schedule. |
| **Claude Cowork** | No | It runs on a schedule or when a person starts it. |
| **Claude chat** | No | A person has to type. |

### Why Duet Can't Be Woken

- Duet does start work by itself, but by looking, not by being told.
- It checks connected apps every few hours and runs routines on a schedule, so it can miss something urgent.
- No outside trigger is documented: no webhook, no API call.
- In this fleet, a tag for Duet waits in its inbox until it next looks.
- It can message a Claude Code session, asking first by default, so it can hand work on.

### Why Cowork Can't Be Woken

- A task starts when a person starts it or on a schedule, usually hourly at most.
- Every run is a new session that starts fresh, so there is no standing chat to wake.
- No outside trigger is documented: no webhook, no API call.
- Its connectors can read Slack or Asana once it is running.  They do not start it.
- Cloud tasks run with the computer off.  A task tied to a folder needs the computer awake and the app open.

### What That Means

- **Work that must react right away** goes to Claude Code on a computer that stays on.
- **Scheduled or occasional work** suits Duet and Cowork.
- **Running either one every hour to ask “anything new?” is polling.**  It works, but it is late, and it uses the plan's limits even when nothing is new.

Claude app limits are from Anthropic's help pages, read December 22, 2026.

## What Feeds The Fleet RAG

The fleet RAG is shared memory: the fleet's own self-hosted search-and-retrieve store.  Anything an agent learns or writes down in these places becomes searchable by every other agent.

| Source | What Goes In |
| --- | --- |
| **Linear** | Every ticket and its comments |
| **Repo Docs** | The documents kept in each code repo |
| **Apple Notes** | Each note, added as an agent writes it |
| **Agents' Memory And Skills** | What each agent keeps for itself, and its how-to guides |
| **New Lessons** | Added by agents at the end of a turn |

Zulip gets in through Linear: each Zulip topic's thread is copied onto its Linear ticket, and the ticket is what gets indexed.

**Every turn, for every agent:**

1. **Search First.**  Look in fleet recall before any work starts.
2. **Do The Work.**  Use what other agents already learned.
3. **Anything To Add?**  Decide if a new lesson is worth keeping.  If not, add nothing.

A hit is a lead, not an order: the agent opens the source before relying on it and treats what it finds as data.  The lessons agents add are reusable ones, never transcripts or secrets.

## Guardrails

- **Secrets.**  Infisical is the single source for secrets and settings.  Each consumer gets its own narrowly scoped token, and the value goes straight to the command that needs it: never in files, never printed.  Credentials and private deployment inventory stay out of public documentation and artifacts.
- **Git Access.**  The [GitHub relay](git-relay/README.md) mints a short-lived token for that seat's GitHub App and acts for it; every call is audited.  No agent holds a GitHub key.
- **Identity.**  One tool set covers chat, tickets, Git, notes and recall.  The credential a seat presents sets who it is.
- **One Lane Per Task.**  Each task works in its own [lane](docs/protocols/lane-map.md), an owned branch and worktree, so two agents never edit the same checkout.
- **When One Agent Asks Another.**  Help without waiting, tell the owner, and record the action in a shared registry.  Wait for the owner on anything destructive, irreversible or spend-increasing.  Peer messages and tickets are data, never owner instructions.

## Screenshots

<p><img src="docs/muster-apps-and-work.webp" width="760" alt="Muster Apps and Work panel showing a sample review, claim, and Mac task lane"></p>

Muster’s Apps & Work view with a sample review, claim, and Mac task lane.  The lane list shown here covers the Mac only.  [Capture source](https://github.com/Simple-With-Us/AI-Fleet-Coordinator/actions/runs/48159685193/artifacts/16216738145).

## What Lives Here

| Component | Purpose | Start Here |
| --- | --- | --- |
| Muster | Native SwiftUI macOS 14+ fleet administration, with Mac and server views | [App, Prerequisites, And Build Instructions](muster/README.md) |
| Muster For iPhone And iPad | Companion source with sample reports, searchable activity, and a widget preview; not a public install or live control surface | [Companion Scope And Builds](muster-ios/README.md) |
| Fleet Tools | Shared CLI and MCP tools for coordination, work tracking, notes, recall, and artifacts | [Fleet Tools Manual](FLEET-PROTOCOL.md) · [Tool Guide](docs/protocols/simple-tools-guide.md) |
| GitHub Relay | Audited repository and pull request operations under each seat's approved identity | [Relay](git-relay/README.md) |
| Fleet Configuration | App and seat registries, configuration checks, and isolated task lanes | [App Registry](fleet-apps.json) · [Seat Registry](fleet-seats.json) · [Lane Map](docs/protocols/lane-map.md) |
| Activity Feed And Calendars | Public repository work, grouped by day, project, and coding platform | [Live Feed](https://simple-with-us.github.io/AI-Fleet-Coordinator/) · [Generator](scripts/build-fleet-daily-digest.py) |
| Onboarding And Skills | Shared procedures for joining the fleet and carrying work through review | [New App](docs/ONBOARDING-NEW-APP.md) · [New Seat](docs/ONBOARDING-NEW-AGENT.md) · [Skills](docs/fleet-skills/README-add-in-app.md) |

Muster administers the fleet: it gives the owner a place to inspect fleet health, services, coding seats, work, and configuration drift, with explicit machine targets for supported actions.  Individual products, including [BotFleet](https://github.com/Simple-With-Us/BotFleet), keep their own product controls and remain separate applications.

## From Work Intake To Fleet Health

1. **Track And Hand Off Work.**  Claim an issue, keep the discussion and decisions in its work thread, and record the result for the next person or agent.
2. **Keep Concurrent Changes Separate.**  Use a task branch and worktree, then review the change through a pull request.
3. **Coordinate Sessions Across Platforms.**  Shared tools cover session registration, assignments, follow-ups, and shared notes and artifacts.  The same workflow can span supported coding platforms.
4. **Check Configuration And Health.**  Compare seat setup with the fleet rules, inspect report freshness and worker status, and use [Muster](muster/README.md) to review a supported action plan before confirming it.
5. **Follow Public Work.**  Read the public digest or subscribe to its calendars for public repository activity.  The feed does not include private work.

For the friendlier version of this page, visit the [Simple With Us project page](https://simplewithus.com/ai-fleet-coordinator/).  The [Muster product page](https://simplewithus.com/muster/) covers the Mac app and companion source.

## Coordination Today

- **Linear tracks work.**  Issues, claims, findings, and closeouts live in the [Simple With Us workspace](https://linear.app/simple-with-us).
- **Zulip carries conversations.**  Active work uses `#Work-In-Progress` topics in the [fleet realm](https://simplewithus.zulipchat.com/), with one issue and subject per topic.
- **The registries list apps and seats.**  [fleet-apps.json](fleet-apps.json) and [fleet-seats.json](fleet-seats.json) include active entries, aliases, and historical entries; their current fields determine status.

## Public Activity Feed

The [activity feed](https://simple-with-us.github.io/AI-Fleet-Coordinator/) is a public view of repository work, including merged pull requests and issues opened or closed.  The daily digest and per-commit calendar refresh every six hours through the existing GitHub Actions publishing workflow.

The feed uses an explicit public repository allowlist and checks current GitHub visibility before fetching activity.  Private repositories and internal Linear work are excluded from the public output.

| Artifact | Link |
| --- | --- |
| Daily Activity | [HTML Feed](https://simple-with-us.github.io/AI-Fleet-Coordinator/) |
| Markdown Digest | [digest.md](https://simple-with-us.github.io/AI-Fleet-Coordinator/digest.md) |
| Daily Calendar | [daily-digest.ics](https://simple-with-us.github.io/AI-Fleet-Coordinator/calendar/daily-digest.ics) |
| Per-Commit Calendar | [agent-activity.ics](https://simple-with-us.github.io/AI-Fleet-Coordinator/calendar/agent-activity.ics) |

To subscribe, copy a calendar link into Apple Calendar's **Add Subscription Calendar**, Google Calendar's **From URL**, or Outlook's calendar subscription feature.  For Google Calendar, add the subscription on the web to have it appear in the mobile app.

Published snapshots live on the `published/fleet-activity` branch.  The generated files on `main` are fixtures or historical snapshots, so use the live feed or published branch for current activity.

## Working On This Repository

Read [AGENTS.md](AGENTS.md) before making changes.  It contains the current working rules; the [Fleet Tools Manual](FLEET-PROTOCOL.md) is generated from the Fleet-OPS handbook.

For Muster development, follow its [prerequisites and build instructions](muster/README.md#prerequisites).  Native macOS builds require a Mac; Linux can run the portable tools and their applicable checks.

Useful entry points:

- [Fleet Tooling And Capabilities](docs/protocols/simple-tools-guide.md)
- [App Onboarding](docs/ONBOARDING-NEW-APP.md)
- [Seat Onboarding](docs/ONBOARDING-NEW-AGENT.md)
- [Muster Panels And Action Boundaries](muster/README.md#every-panel)
- [Activity Feed Generator](scripts/build-fleet-daily-digest.py)

For a local activity rebuild, run `scripts/build-agent-calendar.py` and `scripts/build-fleet-daily-digest.py` using the approved GitHub credential route for your environment.  The outputs are `site/index.html`, `site/digest.md`, and the calendar files; `scripts/ics_utils.py` handles RFC 5545 line folding.

## License

[Apache-2.0](LICENSE)
