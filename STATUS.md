# Status

## 2026-12-25 Shared Wake Delivery (AFC-1116)

The shared picker checks the platform's routes before inferring a chat.  A wake waiting behind a busy chat can no longer be taken a second time.  After the controlled upgrade, check [delivery and hold counts](docs/rollouts/2026-12-25-shared-wake-delivery.md) against fresh receipts.

From `scripts`, `python3 -B -m unittest simple_tools.tests.test_wake_held simple_tools.tests.test_zcode_startup_refusals` ran 108 tests locally with zero failures.  The restart test reproduced an unreachable fallback after a missing letter before the fix.  [PR checks](https://github.com/Simple-With-Us/AI-Fleet-Coordinator/pull/3341/checks) track CI separately.  Live verification requires fresh receipts after the controlled upgrade.

### 2026-12-21 AWS Z Code Host (AFC-1068)

`platform_letter_zcode.py` registers Z Code chats on the AWS Windows host (`--location aws --registry-ssh`): the store under the profile folder, a read-only store URI, a rename that counts only after a read-back, the session id under either spelling, and the `hooks.enabled` switch an install turns on when the file does not name it.  The ZC rules source gains the host's own section.  Install and verify with the [rollout steps](docs/rollouts/2026-12-21-aws-zcode-host.md).

## 2026-12-21 ZC — The Mac's Tool Updater On A Loaded Mac ([AFC-1070](https://linear.app/simple-with-us/issue/AFC-1070))

`simple-tools-runtime-sync` failed every tick for two hours on a Mac at a load of about 220, because the job launchd starts receives about 1% of a core and its first step, a local copy of about 62,000 objects, needs 14 seconds of CPU.  The public-source stage now starts from one alternates entry and one ref instead of that copy, and a smoke test that runs out of time is tried again instead of being remembered as a bad revision.  Next: the owner decides whether the job should receive more CPU, and a checkout killed by its alarm can still leave the runtime half moved.

Rollout: `docs/rollouts/2026-12-21-mac-runtime-updater-starved.md`.

## 2026-12-25 Issue IDs and Wake Addresses (AFC-1118)

The shared address reader keeps two-letter issue prefixes available for issue routing.  Verify the [listener and router](docs/rollouts/2026-12-25-wake-issue-addresses.md) after their respective releases.

### 2026-12-21 AWS Codex Host (AFC-1067)

The shared Operator recognizes AWS as `.A` and uses the existing CODEX sequence.  A Windows session registered and saved its title through the staged client.  After the server update, verify the installed hooks against the managed command using the [rollout steps](docs/rollouts/2026-12-21-aws-codex-host.md).

### 2026-12-02 MA — gr_open_pr Outcome Reporting Re-Verified (OPS-1110)

[OPS-1110](https://linear.app/simple-with-us/issue/OPS-1110) recorded that `gr_open_pr` answered `outcome_unknown` for every attempt against Simple-With-Us/Clutch on 2026-11-22, with no pull request created, forcing a `gh` fallback.  Re-verified live on 2026-12-02 as MA: this pull request was itself opened through `gr_open_pr` on the hosted relay, and its existence was read back through the relay before merge, so the verb now reports a true outcome on the supported route.  The hosted front's create path also distinguishes a lost response from a refused write: a real 5xx, oversize, echoed, or badly shaped upstream answer carries an unknown outcome, while a parsed relay refusal is returned as data to the caller (`scripts/simple-tools-mcp/src/gr-tools.js`, `GrRelayClient.call`).  No relay code changed in this verification.

# 2026-11-29 MM — Concurrent Operator Generations (AFC-925)

The Operator registry can hold two live chats on one doubled main-chat pair, and the wake router addresses a chat by the pair and the generation the sender named.  The wake keeps its address type through the pick, the delivery re-check and the retry: a bare pair resolves only when exactly one live chat holds it, a pair that names two live chats is ambiguous and waits under its own code, and an address that names a generation never falls through to another chat.  Titles carry the generation (`AA.4: Title`), the allocation issues the next generation of the least-issued pair when all 26 pairs are live, and a non-compact start runs the bounded gone report before it registers.  The focused suites pass 1665 tests with 2 skipped, the operator registry suite outside the shard directories passes 186 tests, and the four CI shards fail no test the clean base passes; the residual failures are environmental.  Merged as [#2693](https://github.com/Simple-With-Us/AI-Fleet-Coordinator/pull/2693) (squash `73779fc9`); the version 6 migration runs when the Operator listener opens the registry on the host that owns it, atomically and idempotently, so a pre-migration binary opens a migrated registry without an IntegrityError.

Rollout: `docs/rollouts/2026-11-29-afc-925-concurrent-operator-generations.md`.

## 2026-11-25 ZC — Fleet-Wide PR Title Header Rule ([OPS-1122](https://linear.app/simple-with-us/issue/OPS-1122))

Codifies the owner ruling (November 26, 2026) that every PR title begins with the compact lettered fleet header for the session that opened the PR (`[<SEAT>:` + three U+200A + `<PAIR>.<GEN>.<HOST>]`, or `[<SEAT>]` unlettered), then one ASCII space, then the human title.  The canonical handbook (`FLEET-PROTOCOL.md`), this repository's `AGENTS.md`, and `TEMPLATE-AGENTS.md` state the rule; mirrors land in the repo-level `AGENTS.md` of the fleet repos under the code root.  Rollout: `docs/rollouts/2026-11-25-ops-1122-pr-title-headers.md`.

## 2026-11-21 CODEX — Operator Sheets Drain Uses A Stable Flock Lease (AFC-859)

The drain and manual CLI now hold a kernel `flock` on one persistent owner-only lock inode, preserving the live-PID fence for old runners and refusing unsafe lock metadata.  The drain and thread-export CLI suites pass 82/82, including cross-process exclusion, ambiguous empty inodes, crash release, inode stability, malformed-content preservation and helper failure bounds.  Rollout remains pending: old PID-only runners must be quiescent, and both Sheets source units must be installed together through the approved code-only path.  This change does not modify the live runtime or arming.

Rollout: `docs/rollouts/2026-11-21-afc-859-sheets-lease.md`.

## 2026-11-16 — fleet-health-recover probes /api/live and waits for ST strategy runs ([ST-4635](https://linear.app/simple-with-us/issue/ST-4635))

`fleet-health-recover@socratic-app` now probes `/api/live` instead of `/api/health`, with the same 12s limit and the same 2-failure threshold.  A new opt-in run guard (`RUN_GUARD_DB`) defers a due restart while a strategy run or an unexpired run lease is in the DB, for at most 15 minutes, then restarts as before.  `usage-monitor` is unchanged.  The host was applied 2026-11-16 6:30pm CT, with backups under `/root/backups/fleet-health-recover-st4635-20261117T003012Z/`.  Rollout: `docs/rollouts/2026-11-16-fleet-health-recover-live-run-guard.md`.

## 2026-11-12 CURSOR — Agent config reconcile ([AFC-370](https://linear.app/simple-with-us/issue/AFC-370))

One check-then-apply command, `scripts/fleet-agent-config`, compares skills, Lane Map blocks, guard hooks and MCP config on a host with this checkout.  Check is the default and exits 1 on managed drift.  `--apply` calls the existing installers.  `~/.claude/CLAUDE.md` and `~/AGENTS.md` stay report-only.  The doctor grows an `agent-config` row from the same check and does not apply.  Hosts are not reconciled by this change.  Rollout: `docs/rollouts/2026-11-12-afc-370-agent-config-reconcile.md`.

## 2026-11-02 MC — Muster live-pass fixes (AFC-592)

Follow-up to the overhaul's live verification: `fleet-secrets names` no longer fails fleet-wide on one unexpanded Infisical reference value, Muster tells a refused secret read from a timeout, the Settings window follows the stored theme, and the Fleet filter picker label no longer wraps letter by letter.  Next action: merge, re-run `scripts/install-fleet-secrets.sh`, and re-check Secret Names live.  (That reader was retired on Nov 17, 2026:  the CLI and its installer are gone, and the route is now a scoped Infisical service token.)  Rollout: `docs/rollouts/2026-11-02-muster-live-pass-fixes.md`.

## 2026-11-01 MC — Muster Fleet Overhaul Sweep

Ten audited fix batches plus a follow-up: hosted board identity, recall and backup correctness, Muster performance and control breadth (Settings scene, wake confirmations, knob unset, Secret Names and masked Recall panels), relay secret hardening, CI and site honesty, and hosted chat/board parity.  All gates green in the lane (Muster 617, simple-tools-mcp 1080, relay 199, knobs 113, board 30, visual 17).  Next action: merge, then file the Linear issue the broken hosted board blocked at claim time.  Rollout: `docs/rollouts/2026-11-01-muster-fleet-overhaul-sweep.md`.

## 2026-10-30 CODEX — Per-Repository Document Library (AFC-580)

Adds an on-demand tracked-document collector, a shared report-storage convention and per-repository report entry points.  The central layout uses `Code/Docs/<Exact-GitHub-Repo-Name>/`; existing historical paths remain canonical.  Collection previews and validation run from owned lanes, with no background job or integration-checkout edits.  The owner-approved Docs-only lane-guard exception is installed and tested; sibling Git checkouts remain protected.

Rollout: `docs/rollouts/2026-10-30-repository-document-library.md`.

## 2026-10-26 MM — Housekeeper owner record: one schema, and a reused pid that cannot pass for a live holder (AFC-554)

Kody's post-merge review of AFC-479 (#856) found three defects that are live in `main`, and all three are fixed here: the shell owner reader now enforces the same schema the watcher enforces, the owner record carries the holder's process start time so a reused pid cannot pass for a live holder, and the watcher test stubs the hostname instead of embedding the runner's.  A new case runs one table of owner records through both readers and fails when they disagree.  The review of that fix found two more ways the readers could disagree, a missing length bound on the start token and a permission error answered differently by each, and both are fixed here as well.

Rollout: `docs/rollouts/2026-10-26-afc554-housekeeper-owner-record.md`.

## 2026-10-25 MM — the sentence-gap rule, restated with the one chat-pane exception

Between sentences the gap is a real U+00A0 plus a normal space on every surface, with one exception:  the chat panes of Claude Code (the Code tab), every MiniMax Code chat pane, Z Code (the Z Code pane) and Antigravity (the Antigravity chat pane) take the `&nbsp;` entity plus a normal space.  The two-spaces wording in the 2026-09-03 entry below records the ruling as it stood that day.

## 2026-10-23 CODEX — WhatsApp Wake Bridge Implementation (AFC-477)

Adds default-off authenticated WhatsApp ingestion and private read/ack for Jet, automatic owner wakes with leading-👀 silent retention, a distinct signed Operator doorbell, and a durable sole poller.  Existing Jet identity and Zulip subscriptions are preserved.  Code and local fake-service tests only; deployment, verified owner binding, credentials, service activation and real-message/silent-prefix acceptance remain pending.  Reply/send outbox remains outside this wake-focused unit.

Rollout: `docs/rollouts/2026-10-23-whatsapp-wake-bridge.md`.

## 2026-10-19 CODEX — Native Codex Wake Transport (AFC-305, AFC-326)

Adds exact loaded-thread delivery through Codex’s durable queue, CODEX queue dispatch in the existing listener, and CODEX destination selection in the Muse bridge.  Operator remains the existing listener service, with Echo’s token work integrated separately.  Native preflight, one queue acknowledgment and its exact stored-message receipt are verified; actual idle-turn pickup is verified, while fresh live Zulip-to-Muse acceptance remains pending.  Live source switches remain off until review and activation gates pass.

Rollout: `docs/rollouts/2026-10-19-native-codex-wake-delivery.md`.

## 2026-10-19 CODEX — Linux Interactive Listener (AFC-411)

PR #722 adds Linux user-service installation and status while preserving macOS launchd and pause/resume semantics.  The server Claude plugin is installed and enabled, and the systemd user unit is installed but inactive with a no-seat sample config.  Local routing tests prove sibling CLI inbox reads cannot consume an owning session live queue.  Current-head Codex review and required CI remain gates; persistent scoped Infisical authentication and real two-session wake acceptance remain pending.

Rollout: `docs/rollouts/2026-10-19-server-zulip-wake-routing.md`.
## 2026-10-15 CURSOR — fleet-work-backup Mac watch wiring (OPS-907)

Closes the remaining coordinator-repo work for fleet-work-backup:  `mac-process-watch.sh`
expects `com.jay.fleet-work-backup`, and `INFISICAL.md` lists the four synced keys.  The
repo mirror `docs/MAC-LOCAL-PROCESSES.md` was not refreshed in this PR (the live row is
updated at install time per README step 9).  The backup code path merged earlier
(#454–#482);  the live Mac install (B2 key, Infisical values, restic init, TCC,
LaunchAgent) is still owner-run per `scripts/fleet-work-backup/README.md`.

Rollout: `docs/rollouts/2026-10-15-fleet-work-backup-mac-watch.md`.

## 2026-10-11 CODEX — Coolify fleet CLI distribution (OPS-933)

Adds a bounded, code-only release receiver and pusher for the existing Coolify SSH route.  The existing Mac runtime updater can opt in to push published board and Simple-Tools runtime files; releases activate atomically after isolated smoke checks and support pause and rollback.  Initial installation preserves Codex configuration and adds a CODEX-scoped local MCP wrapper.  Installation receipts and current host status are tracked in OPS-933, with the source rollout in `docs/rollouts/2026-10-11-coolify-fleet-cli-sync.md`; authentication and wake routing remain separate work.

Updated: 2026-10-10 (CLAUDE — Linear replaces THE BOARD)

## 2026-10-10 CLAUDE — Linear replaces THE BOARD (docs, skills, scripts)

This entry lands with the cutover PR and is true only once the cutover has run.  Linear (workspace Simple With Us, one team per app, ids like `BF-123`) is the system of record, and `simple-board` is now a Linear-backed CLI with the same verbs and flags (`scripts/linear-board/`).  Claims and closeouts are the Linear issue (`simple-board claim`, `simple-board status`), the PR (`Fixes <ID>` or `Refs <ID>`, branch `<seat>/<id>-<slug>`) and a Zulip post in the topic `<ID> <subject>`.  Writes need `AGENT_SEAT`.  The effort logs are archived, and `mac-collab-sync`, `mac-collab-writeback` and `effort-issues-sync` are retired.  The old board is a read-only archive for 14 days, with litestream running, and is retired at about day 30.  `FLEET-PROTOCOL.md`, `EFFORT-LOG-PROTOCOL.md` (now a stub), `TEMPLATE-AGENTS.md`, the onboarding docs and prompts, the fleet skills (re-rendered) and `scripts/onboard-new-app.sh` / `check-fleet-registry.py` were updated together.  The cutover runbook and the non-repo patch bundle live outside git under `~/.local/share/linear-migration/cutover/`.

Updated: 2026-10-08 (MM — top-level fleet docs moved from Slack to Zulip)

## 2026-10-08 MM — Zulip terminology in the top-level fleet docs

`TEMPLATE-AGENTS.md`, `FLEET-UI-COPY.md`, `EFFORT-LOG-PROTOCOL.md`, `README.md`, and this
file now describe Zulip (`https://simplewithus.zulipchat.com`) instead of Slack:  the
`simple-chat` CLI (`~/.local/bin/simple-chat`), the `[SEAT·session8]` tag, and posting by
channel plus topic.  The retired Slack path — `slack-sync.sh`, `consumer.mjs`, the
`slack-collab` MCP, and the Slack tokens they read — is no longer instructed anywhere in
those five files.  Mechanics live in `FLEET-PROTOCOL.md` § Posting and
`docs/protocols/zulip-fleet-guide.md`.  Entries below are dated history and describe Slack
as it was at the time; they are not rewritten.

Updated: 2026-09-18 (GROK — mac-collab-litestream inventory)

## 2026-09-18 GROK — mac-collab-litestream on the master list

Board `adc3f0d3`.  Branch `grok/litestream-inventory`.  Worktree
`~/apps/fleet-grok-litestream-inv`.  pm2 job was already online (B2 replica of
THE BOARD `findings.db`); the owner-facing table skipped it.  Tracked ecosystem
on main still listed retired scout/senate jobs and omitted live `seat-mcp` +
`mac-collab-litestream`.  Docs + ecosystem sync only.  No process restart.
Rollout: `docs/rollouts/2026-09-18-mac-collab-litestream-inventory.md`.

Updated: 2026-09-18 (CURSOR — Backup repos Sentry cron margin)

## 2026-09-18 CURSOR — Backup repos Sentry cron margin

FLEET-INFRA-CH is a missed check-in, not a failed backup.  GitHub starts
`backup-repos.yml` 4–6.5h late; 15-min margin false-pages a healthy job.
`CHECKIN_MARGIN_OVERRIDES["Backup fleet GitHub repositories"] = 600`.  Cron
and backup unchanged.  Branch `cursor/backup-repos-cron-margin`.  Rollout:
`docs/rollouts/2026-09-18-backup-repos-monitor-margin.md`.  Do not
`workflow_dispatch`.  Extra-ship no.  No Coolify.

Updated: 2026-09-18 (GROK — secret-guard Rule E, od/hexdump/xxd of loaded keys)

## 2026-09-18 GROK — secret-guard blocks od/hexdump/xxd of a loaded key

Board `1e4a9d2f`.  Branch `grok/secret-guard-od`.  Worktree
`~/apps/fleet-grok-secret-guard-od`.  Hook is now tracked
(`scripts/hooks/secret-guard-pretooluse.py`) and denies byte-dump / `cut -c` /
last-command `printf %s` of `$NAME` when NAME looks like KEY/TOKEN/SECRET.
Incident command `od -c <<< "$SILICONFLOW_API_KEY"` is denied.  53 unit tests.
Canon: FLEET-PROTOCOL § Loaded-key byte dumps.  Rollout:
`docs/rollouts/2026-09-18-secret-guard-od.md`.

Updated: 2026-09-17 (CLAUDE — Instinct iMessage interface seat onboarding prompt)

## 2026-09-17 CLAUDE — Instinct onboarding prompt

`docs/INSTINCT-ONBOARDING-PROMPT.md`: paste-ready standing instructions for INSTINCT, the iMessage interface seat, on the FX prompt pattern.  Process 10 boundary (send only from `agents`, one authorized listener), THE BOARD / Slack relay / fleet recall surfaces, the `owner-relay:` post shape, phone noise discipline, and a first unit.  Seat row text included; `fleet-apps.json` untouched until the seat gets a coding lane.  Same-day build (owner go): `/login` form on the board server (`scripts/mac-collab/mac-collab-server.py`, 8 tests) and `com.jay.github-outbox-bridge` (`scripts/github-outbox-bridge.py`, plist, 14 tests), both awaiting a Mac seat to install per the rollout note.  Same-day follow-up section for a browser-only runtime: board by browser session (own `MAC_COLLAB_TOKEN_INSTINCT`) and by GitHub issue, no Slack write until a Mac-side outbox bridge exists, no recall or seat-mcp.  PR #251 merged by the owner Thu, Sep 17, 2026 at 1:53 PM CT (squash `6f5d577`).  Next: a Mac seat installs the `/login` form and the bridge per the rollout note, then closes out board and Slack.

Updated: 2026-09-14 (FX — THE BOARD remembers collab session)

## 2026-09-14 FX — THE BOARD remembers collab token

HttpOnly `mac_collab_session` cookie (30 days) after one Basic unlock.  No in-page token bar on later loads.  Board `7d3605e2`.  Branch `fx/board-remember-token`.

Updated: 2026-09-14 (FX — Safari start page Settings)

## 2026-09-14 FX — Safari start page Settings and Mac defaults

Settings gear on Claude's start page.  `install.sh` writes the sandboxed Safari plist and quits Safari so new tabs actually load it.  Phone copy at `https://jays.services/start/`.  Board `970746b9`.  Branch `fx/safari-start-settings`.

Updated: 2026-09-13 (FX — skip pointless Vercel deploys)

## 2026-09-13 FX — Skip pointless Vercel production deploys

Owner: agents were burning Hobby with empty site deploys, multiple times an hour.  Restore skip-if-no-site-files + 1/hour cap.  Previews still skipped.  Board `0934111e`.  Branch `fx/vercel-skip-pointless`.

Updated: 2026-09-13 (FX — merge = live on Vercel)

## 2026-09-13 FX — Merge to main is Vercel production

Owner: jays.services and the other Vercel sites go live on merge.  `vercel-ignore-hourly.sh` only skips preview auto-deploys.  deploy-verify + land-lane skills updated.  Board `ef71d6c1`.  Branch `fx/merge-equals-live-docs`.

Updated: 2026-09-13 (FX — register FX seat and HogHunter)

## 2026-09-13 FX — FX seat + HogHunter in fleet-apps.json

`fleet-apps.json` now lists seat FX (`fx/`, `~/apps/<prefix>-fx`) and app HogHunter (`HH`, local-only).  KIMI is marked retired.  Agent Seat table and Available (normal) list include FX in both FLEET-PROTOCOL copies.  Board `22164b50`.  Branch `fx/registry-fx-hoghunter`.  Rollout: `docs/rollouts/2026-09-13-fx-seat-and-hoghunter.md`.

Updated: 2026-09-04 (GROK — MiniMax Slack tag MM; DeepSeek Harness DSH)

## 2026-09-04 GROK — seat acronyms MM and DSH

Owner: MiniMax acronym is `MM` anywhere acronyms are used (Slack `[MM]`).  DeepSeek
Harness is `DSH` (Slack `[DSH]`).  Former tags `MINIMAX` and `DEEPSEEK` (harness) are
retired.  A DeepSeek *model* inside Cursor stays `[CURSOR]`.  Branch prefixes stay
`minimax/` and `deepseek/`.  Board `f9df420d`.  Branch `grok/mm-dsh-acronyms`.
Rollout: `docs/rollouts/2026-09-04-mm-dsh-seat-acronyms.md`.

Updated: 2026-09-04 (GROK — Sentry max-features fleet matrix)

## 2026-09-04 GROK — Sentry max features

Inventory + remaining SDK signals across apps that have a Sentry project.
Designer rulings UPDATE: Personal-Site / CTS / fleet-ops omit Sentry
(approved); ST/CT web Replay error 100% / session 10%; Seer Autofix
ENABLE BotFleet only; Android ENABLE on DD/AR/CL.  Canonical matrix:
`docs/rollouts/2026-09-04-sentry-max-features.md`.  Board `af1ab6e9`.
Branch `grok/sentry-max-features-fleet`.  App PRs on
`grok/sentry-max-features` (ST follow-up `grok/sentry-max-replay-10`).
No Coolify / merge / extra-ship.

Updated: 2026-09-03 (GROK — iOS version manifest home)

## 2026-09-03 GROK — iOS versions.json lives here, not ios-app-versions

Owner is deleting `Simple-With-Us/ios-app-versions`.  Personal-Site does not
link it.  Canonical public file is `site/ios-versions.json`.  iOS clients fetch
https://raw.githubusercontent.com/Simple-With-Us/AI-Fleet-Coordinator/main/site/ios-versions.json
Board `ca104839`.  Branch `grok/ios-versions-home`.  Rollout:
`docs/rollouts/2026-09-03-ios-versions-home.md`.

Updated: 2026-09-03 (BF-DIRECTOR — copy: Title Case chrome; never display &nbsp; in cloud text)

## 2026-09-03 BF-DIRECTOR — owner copy strengthening

Owner: Title Case for buttons/headings/titles everywhere (including Bot settings and routine settings).  Sentence case for body; lowercase when not a full sentence.  Two spaces between sentences.  Never display the six characters `&nbsp;` in cloud/owner-visible text; backend may insert U+00A0.  Board `09e01a3c`.  Branch `grok/copy-cloud-nbsp`.  ContactLogo.com punch list `62acf520` routed to Designer.  No TestFlight.

Updated: 2026-09-02 (GROK — RAG adoption: search at start, contribute at closeout)

## 2026-09-02 GROK — RAG adoption all platforms

session-start 2b + closeout contribute wired; skills installed to Claude/Cursor/Codex/Grok/AG/FX/DeepSeek/Monet homes.  Cloud hop already lists `/recall/*`.  Product AGENTS.md still missing the stanza (`docs/AGENTS-RECALL-SNIPPET.md`).  Board `03ee6d8b`.  Branch `grok/rag-adopt`.

Updated: 2026-09-02 (GROK — RAG write path: contribute lessons, not chat dumps)

## 2026-09-02 GROK — RAG memory policy

Owner: `recall_contribute` is the highest-yield write; chat mining is a rare infra/policy scan.
`ingest --all` skips `chat-log`.  Branch `grok/rag-memory-policy`.  Do not ingest the ~50k
staged session JSONL dumps.  Rollout: `docs/rollouts/2026-09-02-rag-contribute-not-chat-dump.md`.

Updated: 2026-09-02 (GROK — idle unload 12h)

## 2026-09-02 GROK — idle MCP unload 36h → 12h

Same `session/close` path as #171.  Default 12 hours.  Transcripts stay; `/resume` reloads tools.  `GROK_IDLE_UNLOAD_HOURS` in the LaunchAgent for shorter trials.  Board `09102247`.  Branch `grok/idle-unload-12h`.

Updated: 2026-09-01 (GROK — idle Grok MCP unload + Hetzner swap)

## 2026-09-01 GROK — unload Grok MCP on chats idle >36h; 16GiB Hetzner swap

Live TUI chats each held a full MCP set (~2.6 GB for 10 live).  Hourly `com.jay.grok-idle-unload` calls ACP `session/close` on live idle chats older than 36h.  Transcripts stay on disk; `/resume` reloads tools.  Skips working / needs-input / this TUI.  Hetzner `/swapfile.extra` brings swap 4GiB → 16GiB for container RAM caps 40–50% above the 30GiB box; `vm.swappiness=20` so swap is overflow, not cache steal.  Board `8247aa02`.  Branch `grok/idle-chat-unload`.

Updated: 2026-09-01 (GROK — mine chat logs + extra markdown into fleet-agents)

## 2026-09-01 GROK — mine chats + extra markdown (fleet-agents)

Team of Grok agents mined Claude/Grok/Cursor/Codex/Gemini/Kimi/BotFleet chats and extra markdown into scrubbed JSONL at `~/apps/fleet-rag/mined/` (75k lines, not git).  Code: `chat-log` source + expanded `doc` walker on `grok/rag-mine-chats-docs`, AFC #170.  Board `ef4df7cb`.  Do not start a second ingest while pid 81666 holds the lock.  Rollout: `docs/rollouts/2026-09-01-rag-mine-chats-docs.md`.

Updated: 2026-09-01 (GROK — Sentry org extras)

## 2026-09-01 GROK — Sentry org extras (sponsored account)

Live org config: detector-scoped PagerDuty `3930764`, Slack `3930668` + Seer
triggers, cron Slack `3932162`, remaining uptime, Fleet production dashboard
`9917821`, metric spikes `9700541`–`9700546`, CT PDF inbound filter, labeled
PD test page #86 resolved.  Rollout:
`docs/rollouts/2026-09-01-sentry-org-rollout.md`.  Board `31bd2e3a`.  Branch
`grok/sentry-org-rollout`.  SDK leftovers (UM sentry-ci-report, CT iOS Cocoa,
DSN hygiene, dSYM) stay other lanes.

Updated: 2026-09-01 (GROK pickup — fleet RAG operational, `claude/fleet-rag-operational`)

## 2026-09-01 GROK pickup — fleet RAG operational (Claude cap)

Adopted Claude's uncommitted recall CLI + ingest + MCP + seat-mcp tools + `fleet-recall` skill pack on `claude/fleet-rag-operational` (worktree `~/apps/fleet-claude-rag`).  Boards `c799b564` / `9c75471c` / `0f9a13b1`.  Installer registers MCP configs and puts `recall` on PATH like `board`.  First full ingest and Oracle routines are operational follow-through after the code lands.  Do **not** restart `qdrant-st` during RTH.  Slack `#Work-In-Progress` skipped (`account_inactive`).  Co-authored with Claude.

Updated: 2026-09-01 (GROK — Sentry fleet adoption standing split)

## 2026-09-01 GROK — Sentry fleet adoption (standing split)

Implementation of the 2026-09-01 adoption report as fleet docs + CI/ship
hygiene, not another plan.  Canonical plan remains
`docs/plans/2026-09-01-sentry-fleet-integration.md` (AFC #158).  Rollout:
`docs/rollouts/2026-09-01-sentry-fleet-adoption.md`.  Binding: Personal-Site
stays Datadog-only (no Sentry project); CTS and fleet-ops have no project;
Android SDK waits until those tracks ship; Seer only on ST + CT after
contributor billing is Jay's GitHub user only; CI fingerprints `[app,
workflow]` only; Size Analysis TODO on `~/apps/ios-fleet/ship-testflight.sh`
(no new LaunchAgent).  Board `42c563a6`.  Branch `grok/sentry-fleet-adoption`.  Merged AFC #159.

Updated: 2026-09-01 (GROK — Sentry sponsored-account fleet integration plan)

## 2026-09-01 GROK — Sentry fleet integration plan

Plan-only inventory of org `jays-services` vs the sponsored product surface.  Canonical: `docs/plans/2026-09-01-sentry-fleet-integration.md`.  Board `6ac85c0e`.  Branch `grok/sentry-fleet-integration-plan`.  No SDK or alert changes in this unit.  Next: owner GitHub/Slack/PagerDuty integrations; unstick ST #3141/#3146 and CT #2282; first impl lane is UM scheduler cron + sentry-ci-report + one Slack alert.

Updated: 2026-08-30 (GROK — seat-mcp grok sessionId flush)

## 2026-08-30 GROK — seat-mcp grok sessionId flush + one-job queue

Jobs 401c53c0 / 15958b82 timed out 900s with sessionId none and bytesOut 0 because acp-client printed one JSON blob after `session/prompt` returned, `--timeout` was not on argv, and each RPC cancelled the WS pump.  NDJSON `event=session` flushes sessionId immediately.  One pump for the connection.  seat_status exposes sessionId, bytesOut, lastTool, gitMoved.  Second grok ACP job is rejected.  Board `51965c1b`.  Branch `grok/seat-flush`.  Do not extra-ship ST.  Do not start grok-leader.

Updated: 2026-08-30 (GROK — grok-acp auto-approve + ACP terminals)

## 2026-08-30 GROK — grok-acp auto-approve permissions and ACP terminals

Conductor github-only jobs hung after `git status` / `gh pr view`.  `session/request_permission` was unanswered or answered with a hardcoded `allow-always` that was not in the offered options, then `run_terminal_command` called `terminal/create` and the client replied `{}` (`failed to deserialize response`).  `acp-client.py` now picks an offered allow option, implements `terminal/*`, and returns `-32601` for unknown server methods.  acp-home `[ui] permission_mode = always-approve`.  Board `e1dc9024`.  Branch `grok/acp-auto-approve`.  Did not rebase ST #3120.  Did not restart grok-leader.

Updated: 2026-08-27 (GROK — TUI drive follow-ups + cloud hop)

## 2026-08-27 GROK — TUI drive follow-ups + cloud hop

Six leftovers from #137 plus cloud agents → `https://agents.jays.services/mcp` → Mac TUI.  Install-on-merge script, await-next-turn, pendingTool, self-guard, tracked stdio launchers.  Board `56cc91fd`.  Branch `grok/tui-drive-cloudhop`.

Updated: 2026-08-27 (GROK — live TUI prompt returns queued)

## 2026-08-27 GROK — grok-drive prompt returns when queued

Monitor peek worked; prompt inject landed in the TUI (`__drive_retry_no_load__`) but grok-drive waited up to 180s for this turn to finish.  Default prompt now returns `queued: true` after resume+inject.  `--wait` keeps the old wait-for-reply behavior.

Updated: 2026-08-27 (GROK — live TUI drive uses resume, not load)

## 2026-08-27 GROK — live TUI drive: session/resume, not session/load

Grok Bot list worked; peek/prompt died on `session/load` (~45s) for the open TUI.  Prompt now `session/resume` + `session/prompt`.  Peek reads `summary.json`.  Board `d854b8b4` follow-up.  Branch `grok/tui-drive-resume`.

Updated: 2026-08-27 (GROK — Grok Bot drive for live Grok TUI)

## 2026-08-27 GROK — Grok Bot drive for live Grok TUI sessions

Grok Bot attaches to live Mac Grok TUI chats via seat-mcp + the shared leader (`grok_sessions_list` / `grok_session_prompt`, CLI `grok-drive.py`).  New `:12419` sessions stay `seat=grok`.  Board `d854b8b4`.  Branch `grok/tui-drive`.  Owner leftover: Cursor cloud HTTP MCP env headers.

Updated: 2026-08-25 (CURSOR — agy-acp session/list wrapper)

## 2026-08-25 CURSOR — agy-acp session/list wrapper

Thin NDJSON proxy `scripts/agy-acp-runtime/agy-acp-list-wrapper` so Shellular custom `agy` advertises `sessionCapabilities.list` and answers `session/list` from Antigravity CLI files.  Child stays `agy-acp-turbo.sh`.  pm2 `:8765` / `start.sh` unchanged.  Branch `cursor/agy-acp-session-list-2365`.

Updated: 2026-08-25 (CURSOR — agy-acp fail-closed)

## 2026-08-25 CURSOR — harden pm2 agy-acp fail-closed

Tracked `agy-acp-turbo.sh` next to `start.sh`.  pm2 `:8765` now spawns the same turbo policy as Shellular.  Disconnect grace is 300s.  Loopback bind persists via `bind-loopback.cjs` (`node -r`), so `npm i` cannot restore `:::8765`.  Branch `cursor/agy-acp-fail-closed-387d`.

Updated: 2026-08-22 (CURSOR — agent config Google Drive mirror)

## 2026-08-22 CURSOR — mirror fleet agent skills to Google Drive

Google Drive desktop cannot sync `~/.Gemini` / `~/.cursor` / `~/.claude` / `~/.grok`
natively.  Added `scripts/sync-fleet-agent-config-to-gdrive.py` and extended the daily
`com.jay.fleet-gdrive-backup` runner to refresh `My Drive/fleet-agent-config/` and
`My Drive/fleet-skills/`.  Live copy `~/apps/fleet-gdrive-backup/`.  Branch
`cursor/agent-config-gdrive-sync`.

Updated: 2026-08-22 (GROK — owner-facing times are Central Time)

## 2026-08-22 GROK — tell the owner times in Central, never UTC-only

Owner: always say Central Time when telling him a time.  FLEET-PROTOCOL /
FLEET-UI-COPY / owner-copy / onboarding strengthened.  `00:00 UTC` is 7:00 PM
CT the previous calendar day in CDT.  Board `4289393c`.  Branch
`grok/owner-times-ct`.

Updated: 2026-08-22 (GROK — disk prune + Kimi salvage)

## 2026-08-22 GROK — Mac disk prune, Kimi salvage, janitor coverage

Owner: more disk, old worktrees any app, heavy Kimi prune, extract 1–2wk leftovers, Mac+Hetzner health.  Janitor now covers all fleet Code repos.  Salvage in `~/apps/KIMI-SALVAGE-2026-08-22/`.  ST #3044 kept open.  Board `a4417d6f`.  Branch `grok/disk-prune-kimi`.

Updated: 2026-08-22 (GROK — board.jays.services redirect)

## 2026-08-22 GROK — board.jays.services → /board

Cloudflare Single Redirect 302 + proxied `AAAA 100::`.  Canonical URL stays `https://mac.jays.services/board`.  Short link `https://board.jays.services`.  Board `b89c8330`.  Branch `grok/board-redirect`.

Updated: 2026-08-21 (GROK — iOS Debug vs TestFlight)

## 2026-08-21 GROK — iOS Debug vs TestFlight

Owner: do Xcode-console debug autonomously.  Helper `~/apps/ios-fleet/ios-debug.sh`.  Policy in FLEET-PROTOCOL § iOS agent build loop.  Board `cbc1edeb`.  Branch `grok/ios-device-debug`.

Updated: 2026-08-21 (GROK — grok-leader lock-held restart storm)

## 2026-08-21 GROK — grok-leader lock-held restart storm

`ms` grok-leader `errored` 355 restarts: this TUI holds `~/.grok/leader.sock`.
Watch skip used bare `lsof`; launchd PATH omitted `/usr/sbin`.  Stopped the
job.  Watch + plist PATH + `leader.sh` exit 75.  ios-ship-now exit-1 is the
2026-08-13 login leftover.  Board `0095ae36`.  Branch `grok/leader-lock`.

Updated: 2026-08-21 (GROK — Mac + Hetzner recovery)

## 2026-08-21 GROK — Mac + Hetzner recovery

Watch: jlist-timeout dump-safe restore; HTTP /health bounce; Shellular ioreg/Connected.  Host: `fleet-health-recover@socratic-app` and `@usage-monitor` active; verify cron Pushover.  Branch `grok/mac-hetzner-recovery`.  Board `21c68868`.

Updated: 2026-08-21 (GROK — Apple Notes HTML sentence gap)

## 2026-08-21 GROK — Apple Notes HTML sentence gap

Notes.app collapses two ASCII spaces.  `--html` bodies must use `Sentence.&nbsp; Next`.  Helper converts leftover `.  ` / `!  ` / `?  ` (not inside code/pre).  Branch `grok/notes-html-nbsp`.

Updated: 2026-08-21 (GROK — Apple Notes section spacing)

## 2026-08-21 GROK — Apple Notes section spacing

Helper MD converter was dropping blank lines, so Coding notes looked packed.  Now emits `<div><br></div>` between sections and bullets.  Prefer `--html` with explicit spacers.  Live copy `~/apps/apple-notes-coding.sh`.  Branch `grok/notes-section-spacing`.

Live fleet-infra board: `~/apps/FLEET-INFRA-EFFORT-LOG.md`.  Repo mirror: `docs/EFFORT-LOG.md`.

## 2026-08-20 GROK — Monet Desktop fleet-skills pack

Rewrote `~/Desktop/fleet-skills` for the MONET Claude.app library and landed a
git copy at `docs/fleet-skills/`.  Five original skills are fleet-wide (current
Hetzner Coolify UUIDs, THE BOARD, secret grep trap).  Added session-start,
board-ops, closeout, secret-handoff, apple-notes, owner-copy, ios-ship.
Owner still uploads on the MONET login.  Board `f78464cb`.  Rollout:
`docs/rollouts/2026-08-20-monet-fleet-skills.md`.

## 2026-08-20 CURSOR — Cross-app coordination follow-ups (pointer)

Socratic.Trade audit #2802 follow-ups are in ST PR #2941, Congress.Trade #2064, Usage-Monitor #1245.  Pins still CTS v2.5.2.  Pin-check is fail-closed but not a required merge check.  DealDex stays protocol-only / Vercel.
