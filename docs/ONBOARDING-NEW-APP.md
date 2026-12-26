# Onboarding a new app

Policy + steps for joining an existing or brand-new GitHub repo to this fleet
so agents can work the way we already work on Socratic.Trade, Congress.Trade,
Usage-Monitor, and DealDex.

**GitHub:** https://github.com/Simple-With-Us/AI-Fleet-Coordinator/blob/main/docs/ONBOARDING-NEW-APP.md  
**Sibling (new seat):** [ONBOARDING-NEW-AGENT.md](ONBOARDING-NEW-AGENT.md) · https://github.com/Simple-With-Us/AI-Fleet-Coordinator/blob/main/docs/ONBOARDING-NEW-AGENT.md  
**Protocol:** `/Users/jay/apps/FLEET-PROTOCOL.md`  
Copy `TEMPLATE-AGENTS.md` into the new repo (includes Delegation & model economics + this start-here table).

**Run the script first, then finish the checklist.** The script does the
mechanical clone and `fleet-apps.json` registration.  It creates no lane (Phase 2)
and no effort log (the logs are archived;  Linear is the tracker).  The checklist guides adding
AGENTS.md, CI, the Linear team, and owner-only dashboard steps.

```bash
# from an AI-Fleet-Coordinator worktree (never ~/Code/AI-Fleet-Coordinator)
./scripts/onboard-new-app.sh \
  --repo DealDex \
  --acronym DD \
  --code-dir DealDex \
  --worktree-prefix dealdex
```

`--help` lists every flag. After the script: `python3 scripts/check-fleet-registry.py`.

Canonical inventory: [`../fleet-apps.json`](../fleet-apps.json).

---

## Why this exists

A new folder under `~/Code` is **not** a fleet app yet. Peers will not see it
in Linear, the daily digest, Zulip skim-match, Apple Notes acronyms,
or iOS ship tooling. Agents will also work in `~/Code/<App>` and collide with
the integration tree. This procedure is the fleet's self-propagation rule,
expanded so the next app is not a scavenger hunt.

Equally important: once an app **is** onboarded, no further top-level folder
may be added to `~/Code/` — *except* the integration tree for another
brand-new fleet app.  Per-seat worktrees, lane checkouts, scratch clones,
and `*-wt-*` directories all belong in `~/apps/`, never under `~/Code/`.
The lane guard hook (`scripts/fleet_lanes/lane_guard_hook.py`) denies a new
fleet-repo task worktree or scratch clone under `~/Code/`; `code-main-keeper.sh`
is a mirror-only sync since OPS-1087 and no longer reports stray worktrees.
(Owner ruling 2026-09-25.)

---

## Hard rules

1. **`~/Code/<App>` is the human integration tree.**  It stays on `origin/main`.
   Agents work in a lane at `~/apps/lanes/<codeDir>/<seat>-<slug>`, made
   with `~/apps/lane new <app> <slug>` (`docs/protocols/lane-map.md`; lanes in the old
   `~/apps/lanes/<worktreePrefix>/` places are moved by the layout migration, and flat
   `~/apps/<worktreePrefix>-<seat>` lanes retire where they are).
   **No new top-level folder
   may be added to `~/Code/`** unless it is the integration tree for another
   brand-new fleet app being onboarded via this procedure — strays are
   detected and logged by `code-main-keeper.sh` and pruned by the owner.
2. **Linear, then code.**  The app needs a Linear team keyed by its acronym (Jay creates it, so ask
   in the claim post).  Claim the onboarding issue with `simple-board claim` (writes need your bearer-verified seat) and
   move it to In Progress before substantial edits.  There is no effort log to create.
3. **Claim and closeout:** the Linear issue + `#Work-In-Progress`, and the PR names the issue (`Fixes <ID>`
   or `Refs <ID>`, branch `<seat>/<id>-<slug>`).
   Do **not** add a per-app Grok Bot seat for the new app.  `GROK-BOT` is
   fleet-wide (Cursor cloud), not a lane in `fleet-apps.json`.
4. **Do not wait for the owner to say commit.** Feature branch → PR → merge
   when CI is green.
5. **Never paste secrets.** A secret the owner hands over is a `chmod 600` file path;  fleet keys already in Infisical Fleet-OPS are read with the consumer's own scoped service token.
   Runtime secrets go to Infisical (the app's own project, prod env).  **`prod` is the
   only Infisical environment** (owner decision 2026-10-10):  a new project is created with
   dev and staging, so delete both right away (Project Settings, Environments), and never set
   `INFISICAL_ENV` or `INFISICAL_ENVIRONMENT` to anything but `prod`, in a repo file or a script
   fallback.  `python3 scripts/check-infisical-env.py` flags the common mistakes and CI runs it.
   Never `grep` / `rg` a secrets file without `-o` — `grep '^[A-Z0-9_]+='`
   prints **values**.  Names only: a names-only scoped Infisical read.  Never
   `cat` or Read a secrets file (the flat `~/.secrets/global-api-keys` is retired).  Never `od` / `xxd` /
   `hexdump` a loaded `$KEY` / `$TOKEN` / `$SECRET` variable.
6. **Light theme is the product default.** Dark is opt-in.
7. **Two spaces between sentences** in every human-facing string, including
   App Store listing and review notes (the sentence gap: a real U+00A0 plus a
   normal space).  See `FLEET-PROTOCOL.md` § Sentence Gap and
   `FLEET-UI-COPY.md`.
8. **New DNS-only app zones go on Cloudflare account Usage.Jays.Services.**
   That is an account name, not the hostname `usage.jays.services`.  Create a
   new zone for the app apex (e.g. `contactlogo.com`).  Do not put new-app
   records on `usage.jays.services` or `jays.services`.  Do not mint a
   Cloudflare account, buy a domain, or enable paid Cloudflare products
   without Jay.  Playbook: [DNS-AND-REGISTRARS.md](DNS-AND-REGISTRARS.md).
9. **Default License is Apache 2.0.**  All repositories in this fleet use the
   Apache License 2.0 by default (`Copyright 2026 Jay Wedgeworth`), except
   `Fleet-OPS` which is private and proprietary (`Private.  All rights reserved.`).

---

## Phase 0 — name the app (2 minutes)

Pick and write these down. They never change casually.

| Field | Example | Notes |
|-------|---------|--------|
| GitHub repo | `DealDex` | `Simple-With-Us/<repo>` |
| `~/Code` folder | `DealDex` | Same spelling as the repo when possible |
| Zulip `repo:` | `DealDex` | `repo:` value in every #Work-In-Progress status block |
| Acronym | `DD` | Apple Notes `[DD, Grok] …` |
| Linear team key | `DD` | The acronym;  Jay creates the public team (design section 3) |
| `codeDir` | `DealDex` | Lanes at `~/apps/lanes/DealDex/grok-<slug>`; the folder is the `~/Code` folder name exactly as spelled |
| Worktree prefix | `dealdex` | Legacy flat lane names, an accepted `lane new <app>` query and telemetry tags; no longer a lane folder |
| Visibility | private / public | Match the product |

File and claim one Linear issue on the **AFC** team (`simple-board file --app AFC`) for the onboarding
before you start;  the new app's own team is created by Jay in Phase 4.

---

## Phase 1 — GitHub + local integration tree

### Seed a mirror without running full onboarding

When the GitHub repository already exists and its app is registered in the host's
fleet app registry, run the reviewed script in the host's approved integration
provisioning context. The script reads the registry without changing it and uses
the app's registered `codeDir`, which can differ from the repo name. It reads the
reviewed checkout's `fleet-apps.json` by default. If the host's approved registry
is at a different path, set `FLEET_APPS_JSON` to that file and use the same registry
the host guard uses. The script refuses unregistered repos and ambiguous rows.
Use the host's existing `FLEET_CODE_ROOT`;
the directory must already exist. Run `--dry-run` first to check the destination.
On a Mac with Code in the home directory, for example:

```bash
FLEET_CODE_ROOT="$HOME/Code" ./scripts/onboard-new-app.sh --provision-only --repo DealDex --dry-run
```

Omit `--dry-run` to seed the checkout on `main` with `origin/main` as its
upstream. This mode creates no GitHub repository, makes no protection or registry
changes, and adds no license, lane, build, or runtime. A matching existing
integration checkout is left untouched. A different entry at the destination is
an error. Git still runs through the host's normal guard. A placement denial is a
stop, not permission to use a different Git binary or turn off the guard. The
keeper syncs an existing checkout; a registry entry alone will not seed one.

### Full onboarding

GitHub user accounts **cannot** attach org-wide rulesets to future repos
(there is no org).  `onboard-new-app.sh` therefore upserts
`default-main-protection` on every new app: no deleting/force-pushing
`main`, PRs required, conversation resolution on, zero required approvals
(solo owner), **not** "strict up to date".  After Phase 3 lands a `verify`
job, add it as a required check:

```bash
python3 scripts/apply-github-ruleset.py \
  --repo Simple-With-Us/<repo> --kind product --checks verify
```

Kinds: `product` / `site` / `library` (same PR gate; pass `--checks` when CI
exists) · `infra` (PR gate only — do not require digest/publish jobs).

1. If the GitHub repo does not exist:
   `gh repo create Simple-With-Us/<repo> --private --description "…"`.
2. If `~/Code/<App>` is empty or missing:
   `git clone https://github.com/Simple-With-Us/<repo>.git ~/Code/<App>`.
3. If `~/Code/<App>` already has uncommitted product work, **do not**
   `git init` on top of it. Commit or move that work first.
4. `code-main-keeper` fast-forwards only the repos on its allowlist and reports every
   other `~/Code/*` clone without touching it (AFC-618).  Add the new app's
   folder to `ALLOWLIST_DEFAULT` in `scripts/code-main-keeper.sh`, then copy that file to
   `~/apps/code-main-keeper.sh`.
5. Do **not** create `~/Code/copilot-worktrees/<App>/` or any other new folder under
   `~/Code`.  Lanes are per task and live under `~/apps/lanes` (Phase 2).

---

## Phase 2 — agent lane + first branch

Never edit in `~/Code/<App>` after the clone.  A lane is made per task, by the
seat that is doing the task (`docs/protocols/lane-map.md`):

```bash
export AGENT_SEAT=<your seat tag>         # for example GROK; lane refuses if it is unset
~/apps/lane new <App> fleet-onboard       # lands at ~/apps/lanes/<codeDir>/<seat>-fleet-onboard
cd "$(~/apps/lane path <App> fleet-onboard)"
```

The branch is your seat's registry branch prefix plus the slug (`grok/fleet-onboard`).
Do not pre-create lanes for seats that are not working yet, and do not pre-create six
`node_modules` trees.

`~/apps/lane` reads the registry copy in `~/apps/lane-tools`, so it does not know a
brand-new app until its `fleet-apps.json` row has merged and `install_tools apply
tools` has refreshed that copy.  For the onboarding PR itself, make the first lane from
your AI-Fleet-Coordinator checkout, which already holds the new row:

```bash
cd <AFC checkout>/scripts
AGENT_SEAT=<your seat tag> FLEET_APPS_JSON="$PWD/../fleet-apps.json" \
  python3 -m fleet_lanes.lane new <App> fleet-onboard
```

`scripts/setup-agent-lanes.sh` is retired (it prints a pointer here and exits 2); it
made idle lanes for every agent, which the Lane Map does not allow.

---

## Phase 3 — repo files (first commit on the feature branch)

Copy from any already-bootstrapped app (Usage-Monitor and DealDex are the
smallest references) **or** let `onboard-new-app.sh` drop the stubs.

Required:

| Path | What |
|------|------|
| `AGENTS.md` | Worktree keepout, Zulip coordination stanza (Linear, `simple-board`), verify commands, product traps |
| `CLAUDE.md` | Symlink to `AGENTS.md` |
| `STATUS.md` | Snapshot |
| `docs/rollouts/YYYY-MM-DD-fleet-onboard.md` | This join |
| `.github/workflows/ci.yml` | At least lint/typecheck/test on `ubuntu-latest` |
| `scripts/cloud-setup.sh` | Idempotent Claude Code Cloud / Codespaces install. Setup script cwd is the parent of the clone — see [CLAUDE-CODE-CLOUD-ENVIRONMENTS.md](CLAUDE-CODE-CLOUD-ENVIRONMENTS.md) |

If the repo's `.gitignore` ignores `AGENTS.md` (Grok / Replit leftover),
**remove that line**. The fleet pointer must be tracked.

`AGENTS.md` must include the Inter-agent coordination stanza from
`TEMPLATE-AGENTS.md` § Inter-Agent Coordination, plus the DealDex-style
keepout table with **this** app's paths.

Optional but expected before the app is "done" as a fleet citizen:

- `sentry-ci-report.yml` + `scripts/sentry-ci-report.py` once a `CI` workflow
  exists and `SENTRY_FLEET_DSN` is on the repo.  Fingerprints stay
  `[app, workflow]` only — never branch or SHA.  Do **not** create a Sentry
  *app* project for Personal-Site (Datadog only), congress-trading-shared
  (library; consuming apps report), or fleet-ops (no runtime).
- `auto-update-prs.yml` from `github-workflows-template/`.
- `scripts/infisical-secrets-safe.sh` if the app will use Infisical.
- iOS entry in `/Users/jay/apps/ios-fleet/apps.json` if there is a native app.
- Native iOS onboarding file (`ios/CLAUDE.md`, `clients/ios/CLAUDE.md`, or
  `native/ios/CLAUDE.md`) with bundle ID, scheme, annotated file tree, and a
  pointer to the iOS agent build loop (`docs/protocols/ios-agent-build-loop.md`;
  `xcodebuild` via bash is pre-approved; do not stand up Xcode MCP).
- Claude iOS write-block hook: copy
  `scripts/block-xcode-project-writes.py` → `.claude/hooks/` and merge
  `github-workflows-template/claude-ios-settings.json` into
  `.claude/settings.json`.

---

## Phase 4 — registries (the list every agent must update)

`onboard-new-app.sh` patches these. If you do it by hand, miss none:

### Live machine (`/Users/jay/apps` — not a git repo)

- `FLEET-PROTOCOL.md` — intro app list, Apple Notes acronym table, Zulip
  `repo:` canonical names.  **Do not edit it by hand:**  it is being generated from
  Fleet-OPS `handbook/`, so these rows are a pull request there (the app table is
  `handbook/appendix/reference-tables.md`)
- `AGENT-COORDINATION-QUICKSTART.md` — app table
- `FLEET-UI-COPY.md` — binding apps + theme paragraph
- `TEMPLATE-AGENTS.md` — only if you are changing the template itself
- Linear (Jay only) — a public team keyed by the acronym, with the standard states and label groups (`docs/protocols/linear-migration.md` section 3)
- `ios-fleet/apps.json` + `ios-fleet/README.md` — if native iOS

### This repo (`AI-Fleet-Coordinator`)

- `fleet-apps.json` — **add the row first**
- `FLEET-UI-COPY.md`, `TEMPLATE-AGENTS.md` (keep in lockstep with `~/apps`).
  `FLEET-PROTOCOL.md` is not edited here:  see the handbook pull request above
- `scripts/build-fleet-daily-digest.py` — `DEFAULT_REPOS`,
  `LIVE_EFFORT_FILES`, `REPO_BADGE`, `REPO_APP_ICON`, `REPO_STRIP_ALIASES`,
  CSS color, HTML legend
- `scripts/build-agent-calendar.py` — `DEFAULT_REPOS`
- `agent-logos/app-<acronym>.png` + `agent-logos/README.md` (product apps)
- `README.md` if the new app changes setup instructions

**Google Drive + GitHub source backups.** Do **not** edit a hardcoded repo
list. `scripts/backup-fleet-to-gdrive.py` (Mac launchd
`com.jay.fleet-gdrive-backup`, daily 06:00 local) and
`.github/workflows/backup-repos.yml` both read `fleet-apps.json`. Adding the
row in Phase 4 is enough. Extra git checkouts directly under `~/Code` are
also zipped to Drive (same skip list as `code-main-keeper`:
`copilot-worktrees`, `data`, `Icons - Logos`, `Pionex`). The old
Personal-Site `backup-repos.yml` did not write Drive and is retired.

### Per-app `AGENTS.md` on **other** repos

Only if they hardcode the sibling-app list (rare). Prefer pointing at
`fleet-apps.json` / this doc.

Run `python3 scripts/check-fleet-registry.py` until it is clean.

---

## Phase 5 — Zulip + Notes

1. Read `#Work-In-Progress` (`simple-chat inbox`, `simple-chat topics --limit 30`), then post a
   claim in a work topic such as `AFC-<n> onboard <App>` (the onboarding issue's id):

   ```
   [GROK] repo:  <repo>, AI-Fleet-Coordinator, fleet-infra  |  CLAIMED
   claim:  <branch>
   claimed:  <Day, Mon D, YYYY>
   work:  onboard <App> as a fleet app
   ```

2. After merge: closeout in Zulip (`DONE`, then `simple-chat resolve`), move the Linear issue to Done, write /
   update Apple Notes `[<ACRONYM>, FLEET, Grok] onboard <App>` in folder
   **Coding** via `/Users/jay/apps/apple-notes-coding.sh`.

---

## Phase 6 — owner dashboard (script cannot do these)

Do **not** invent these. Ask the owner or stop after listing them.

| Surface | When |
|---------|------|
| Infisical project (prod is the only env:  delete the new project's dev and staging at creation) | Before any deployed secret |
| Coolify app + domain | Before production web |
| DNS zone (new DNS-only) | New zone for the app apex on Cloudflare **account** Usage.Jays.Services — not on `usage.jays.services`.  See [DNS-AND-REGISTRARS.md](DNS-AND-REGISTRARS.md) |
| `SENTRY_FLEET_DSN` repo secret | Before sentry-ci-report is useful |
| `FLEET_GITHUB_TOKEN` if the repo is private | So digest/calendar see it |
| App Store Connect record + bundle id | Before TestFlight |
| UptimeRobot / PagerDuty | When there is a prod URL to watch |
| Usage-Monitor producer wiring | Only if this app will push telemetry |

Coolify token split still applies: never put `COOLIFY_AGENTS` into Infisical
as app `COOLIFY_API_TOKEN`. See `FLEET-PROTOCOL.md`.

---

## Phase 7 — land

1. PR on the **new app** (bootstrap files).
2. PR on **AI-Fleet-Coordinator** (registries + this doc if you changed it).
3. Merge both when CI is green.
4. Confirm the Linear team exists (Jay) and `simple-board file --app <ACRONYM>` lands in it.
5. Confirm `~/Code/<App>` fast-forwards to `main` (code-main-keeper or
   `git -C ~/Code/<App> pull --ff-only`).

---

## Offboarding An App

The inverse of onboarding.  Do these in order, each through a `claude/*` lane and PR in its owning repo.  Leave historical records intact (the archived effort log, closed Linear issues, merged PR text, old notes).

1. Land a "Retired" banner in the repo README that points at the successor, then close open issues and PRs with a one-line comment and archive the repo (`gh repo archive`).  Disable its workflows and remove its Actions secrets.
2. Stop and unload any LaunchAgent or pm2 job, and mark its row **Retired** in `MAC-LOCAL-PROCESSES.md`, then refresh the Apple Note.
3. Move local checkouts and worktrees to the Trash (never `rm -rf`), after pushing any unpushed work to an `archive/<name>` branch.
4. Remove the row from `fleet-apps.json`, the `DEFAULT_REPOS` and `FLEET_REPOS` lists, the ios-fleet `apps.json`, and `ios-app-versions.json`, then run `check-fleet-registry.py`.
5. Close the app's open Linear issues with a resolution that names the successor (`simple-board status <id> wontfix --resolution ...`), then ask Jay to archive its Linear team.
6. List App Store Connect, Sentry, and Infisical cleanup as owner follow-ups.  ASC app records cannot be deleted once builds exist.

---

## Definition of done

- [ ] `~/Code/<App>` is a git checkout of `Simple-With-Us/<repo>` on `main`
- [ ] The onboarding PR was made from a lane under `~/apps/lanes/<codeDir>/`, not from `~/Code/<App>`
- [ ] `AGENTS.md` is tracked and forbids working in `~/Code/<App>`
- [ ] The Linear team exists (Jay) and `simple-board file --app <ACRONYM>` lands in it
- [ ] `fleet-apps.json` has the row
- [ ] Digest + calendar `DEFAULT_REPOS` include the repo
- [ ] Apple Notes acronym table includes the acronym
- [ ] Zulip `repo:` name is in `FLEET-PROTOCOL.md`
- [ ] `check-fleet-registry.py` exits 0
- [ ] Zulip claim + closeout posted
- [ ] Remaining owner dashboard items are listed, not silently skipped
