# Claude Code Cloud environments (fleet)

How to attach every fleet GitHub repo to [Claude Code on the web](https://claude.ai/code)
and give each one a setup script that actually starts.

## Why existing environments fail

Claude Code Cloud runs the **Setup script** from the **parent** of the clone
(`/home/user`), not the repo root. `git clone` creates a subdirectory named after
the repo (`Socratic.Trade/`, `Congress.Trade/`, …).

A Setup script field of `bash scripts/cloud-setup.sh` therefore exits **127**:

```
bash: scripts/cloud-setup.sh: No such file or directory
```

Socratic.Trade documented this on 2026-07-06
(`docs/rollouts/2026-07-06-cloud-setup-script-cwd-fix.md`). Congress.Trade and
later apps still shipped the bare command.

`.devcontainer/devcontainer.json` `postCreateCommand` does **not** need the `cd`.
Devcontainers already set `workspaceFolder` to the repo root.

## Canonical Setup script (paste this in every environment)

Use the same locator for every app. It works whether cwd is the clone or the
parent of the clone:

```bash
set -euo pipefail
if [ -f scripts/cloud-setup.sh ]; then
  exec bash scripts/cloud-setup.sh
fi
shopt -s nullglob
matches=(*/scripts/cloud-setup.sh)
if [ "${#matches[@]}" -eq 1 ]; then
  exec bash "${matches[0]}"
fi
echo "ERROR: scripts/cloud-setup.sh not found from $(pwd)" >&2
ls -la >&2
exit 1
```

Equivalent one-liner if you prefer the repo name:

```bash
cd <RepoName> && bash scripts/cloud-setup.sh
```

Do **not** point Claude Code Cloud at `startup.sh`. Those files are Cursor Cloud
start helpers (`cd /workspace` + background `npm run dev`) and will fail or hang
in a Claude setup script.

## Network and env vars

| Field | Fleet default |
|-------|----------------|
| Network access | **Full** (Infisical, Coolify, private package fetches) |
| Environment variables | Non-secret selectors only. No API keys. Cloud environments have no secrets store; anyone who can open the dialog can read the values. |
| Base branch | `main` |

Do not paste Infisical client secrets, Zulip bot keys, or the Linear Fleet app's `LINEAR_CLIENT_SECRET` into
the environment dialog. Apps that need Infisical stay keyless in cloud and
resolve secrets only when a scoped read-only service token is bound on a private path.

## Fleet recall in a cloud sandbox

`scripts/cloud-setup.sh` in `AI-Fleet-Coordinator` also wires the sandbox into the
shared fleet corpus, so a cloud seat stops concluding that the corpus is
unreachable when it meets the Cloudflare Access login page.

When `FLEET_RECALL_INFISICAL_TOKEN` is present in the environment (a read-only Infisical service token for the recall project's prod `/` folder), setup reads `RECALL_API_TOKEN`, `CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET` with that token and writes them to a `0600` `~/.fleet-recall.env`.  A missing or malformed token is reported by name and setup still exits 0.  It does not log in with a machine identity, and it does not read `INFISICAL_SHARED_CLIENT_ID`, `INFISICAL_SHARED_CLIENT_SECRET`, or an `INFISICAL_AUTOMATION_*` pair.  It then registers the `fleet-recall` remote MCP server in `~/.claude.json` with `${...}` header **placeholders** — never values.  Load the file before starting the agent:

```bash
set -a; . ~/.fleet-recall.env; set +a
bash scripts/cloud-setup.sh --check     # names and booleans only
```

This does **not** change the rule above: the service token still never goes in the environment-variables dialog, which anyone who can open it can read.  With no token, setup says so, points at [RECALL-ACCESS-CHECK.md](RECALL-ACCESS-CHECK.md), and still exits 0 — a docs/infra repo must not fail a sandbox.

## Repos to add on claude.ai/code

Add each GitHub repo as a Claude Code project, then create (or edit) a named
cloud environment. Suggested environment name = repo name.

| Repo | `~/Code` | Setup does |
|------|----------|------------|
| `Simple-With-Us/Socratic-Trade` | Socratic.Trade | `npm ci` at repo root |
| `Simple-With-Us/Congress.Trade` | Congress.Trade | `npm ci --include=dev` in `app/` |
| `Simple-With-Us/Usage-Monitor` | Usage-Monitor | `npm ci --include=dev` |
| `Simple-With-Us/DealDex` | DealDex | `npm ci --include=dev` |
| `Simple-With-Us/Personal-Site` | Personal-Site | `npm ci --include=dev` in `site/` |
| `Simple-With-Us/Autorotate` | Autorotate | `npm ci --include=dev` in `apps/web/` |
| `Simple-With-Us/ContactLogo` | ContactLogo | `npm ci --include=dev` in `web/` |
| `Simple-With-Us/AI-Fleet-Coordinator` | AI-Fleet-Coordinator | registry check, then fleet-recall credentials + remote MCP (see below) |
| `Simple-With-Us/congress-trading-shared` | congress-trading-shared | `npm ci --include=dev` + build |
| `Simple-With-Us/fleet-ops` | fleet-ops | docs-only no-op |

`Pionex` under `~/Code` is not a git repo. Skip it.

## How to add / edit in the UI

There is no settings URL. On [claude.ai/code](https://claude.ai/code):

1. Connect the GitHub repo if it is missing from the repo picker.
2. Open the cloud-environment selector (cloud icon above the message box).
3. **Add cloud environment**, or hover an existing one and open the settings icon.
4. Name it after the repo. Set network to **Full**. Paste the locator above into
   **Setup script**. Save.
5. Archive stale environments that still use `bash scripts/cloud-setup.sh` after
   you have a working replacement — do not delete (archive only).

CLI `/remote-env` only **selects** an environment. It cannot create or edit one.

## New-app onboarding

`scripts/onboard-new-app.sh` should leave `scripts/cloud-setup.sh` in the new
repo. Then add the GitHub repo on claude.ai/code and paste the locator. See
[ONBOARDING-NEW-APP.md](ONBOARDING-NEW-APP.md).

## Cloud Project Instructions (Copy-Paste)

Project cloud threads on Claude.ai and cloud environments that cannot run repo hooks still receive ST-MCP `instructions` and `guide`. Paste this block into the project's custom instructions so every cloud thread follows the full fleet lifecycle from turn one:

```text
You are operating as a fleet cloud session (host code C).
1. Session letter & title: At session start, call `letter_request` (once AFC-1084 deploys) to receive your Operator identity `<PAIR>.<GEN>.C`. Rename this chat to `<PAIR>.<GEN>.C: Title` using `set_session_title` (or give Jay the `/rename` line if no rename tool exists). Keep the pair and generation for life. Never open a PR without a verified letter.
2. Fleet Recall: Run one targeted `recall_search` at the start of every turn before substantive action. At the end of a session, check for duplicates and call `recall_contribute` only for durable, non-duplicate lessons (never secrets or transcripts).
3. Zulip & Linear: Claim substantial work in Linear (`linear_file` / `linear_claim`) and post the claim in Zulip `#Work-In-Progress` (pass your native `session` id on every Linear, Zulip, and Notes write). Tag each addressed bot once via `to` (do not duplicate `@**Name**` in text). Close out both with every PR link.
4. Pull Requests: Use Fleet Tools `gr_*` verbs. Format PR titles as `[<SEAT>:   <PAIR>.<GEN>.C] Title` (three U+200A hair spaces after the colon, no folder glyph or recipients). Post `@kody start-review` manually when ready, read every finding with pagination, fix or reply with code-based reasons, and arm auto-merge only after the Kody receipt passes.
5. Apple Notes & Writing Rules: Write plans, reviews, handoffs, and completion notes via `notes_create` (passing your native `session` id). Use Title Case for headings, America/Chicago 12-hour AM/PM times with no zone label, real U+00A0 plus one space between sentences, and `OPS` (never `FLEET` as an acronym or recipient). Never print or store secret values.
```

## Cloud Thread Wakes And Multi-Cloud Matrix

Measured on the fleet server (December 24, 2026):

| Platform | Cloud Wake Route | Verified Behavior | Notes |
| --- | --- | --- | --- |
| Claude Cloud (`claude 2.1.353`) | `claude -p --cloud <cse_\|session_> <text>` | Delivered a Zulip wake to an idle cloud chat on December 25, 2026;  validates real `cse_` / `session_` tagged IDs live | Implemented in `claude_wake.deliver_cloud`; routine-started sessions cannot relay (`send_message` works cloud-to-cloud; watched PR comments also wake). |
| Codex Cloud (`codex 0.179.0`) | `codex exec resume --cloud <uuid> <text>` | Reached Codex Cloud gRPC `thread/resume` (`RpcStatus { code: 3 }`) | Implemented in `codex_wake.deliver_cloud`, with nothing on stdin, stdout discarded, and stderr read only for the refusal line.  A turn started in a live Codex Cloud thread has not been measured yet. |
| Cursor Cloud | `CursorCloudTransport.send()` (`POST /v1/agents/<id>/runs`) | Existing-agent follow-up for `bc-*` IDs | Wired into shared wake router via `scripts/simple_tools/cursor_wake.py`. |

## Mac GUI-Session `wake-deliver` Design (AFC-932, Owner Approval Required)

Two Mac failure modes share the same root cause — headless ssh delivery runs outside the logged-in macOS GUI session:

- **Closed Claude Mac chats (`ssh:resume`, `resume-exit-1` / `reply-auth-failed`):** macOS login Keychain is locked or unreachable from a non-GUI ssh process.
- **ZCode Mac chats (`cli-no-model-selected`):** the desktop app stores model selection separately from headless CLI startup.

Proposed shared design (one helper for all platforms, no per-seat copy, pending Jay's approval before touching the Mac): run a user LaunchAgent (`LimitLoadToSessionType = Aqua`) exposing a loopback/Unix socket restricted to `jay` (0600) that executes the existing `simple-chat wake-deliver` handlers inside the logged-in GUI session so Keychain and desktop app state are available without unlocking anything over ssh.
