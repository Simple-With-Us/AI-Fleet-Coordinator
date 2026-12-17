---
name: fleet-infra
description: Find private fleet infrastructure inventory (host addresses, Tailscale mesh names and IPs, Coolify server and app UUIDs, edge and access rules, and the pointer to `INFISICAL-PROJECTS.md` for Infisical project IDs) in `ATTACK-MAP.md` in the private `Simple-With-Us/Fleet-OPS` repo.  Use when locating production hosts, checking edge routing or access rules, or wiring an app to its Infisical project, without leaking that inventory into public repos.  Secrets themselves come only from Infisical, never from this file.
---

# Fleet Infrastructure & Private Inventory Access (ALL AGENTS)

> **This install is for `MC`.**  This stamp names the copy, not your seat.  A seat Jay names, then a launcher seat, then whoami, beats this file.  If none of those is `MC`, stop: do not export `AGENT_SEAT=MC` and do not follow this file's branch, lane, or credential steps.  Legacy chat tag `[MC·session8]` (a search key only;  posts start with the fleet post header).  Notes `Muse Code`.  Branches `muse-code/`.  Lanes:  the path `lane new <Repo> <slug>` prints (`~/apps/lanes/<Repo>/muse-code-<slug>` on the Mac).  Do not inherit another seat's tag from a shared template.  Zulip bot for seat `MC`, credential in Infisical Fleet-OPS `/zulip` (`MC_ZULIP_EMAIL`, `MC_ZULIP_KEY`, `MC_ZULIP_SITE`).  The `simple-chat` CLI also writes the legacy tag `[MC·session8]`, a search key only, never the required post header.

> **Runtime (Muse Code).**  Muse Code (`muse` CLI) is the interactive terminal coding agent (`[MC]`).  Notes name `Muse Code`.  Branches `muse-code/`.  New lanes are made with `~/apps/lane new <app> <slug>` at `~/apps/lanes/<Repo>/muse-code-<slug>`, and `AGENT_SEAT=MC` comes from the `muse-seat` wrapper, never from a guess.  Start `muse` inside a lane; `muse -w` appears to make a worktree inside `~/Code/<App>/.muse/worktrees`, so do not use it.  Distinct from **Muse Assist** (`[MA]`, former tag `[MUSE]`), which is the cloud VM batch compute / creative assistant dispatched via Mac/iOS apps.  Project `AGENTS.md` and `CLAUDE.md` load automatically when the workspace is trusted in `~/.config/muse/trust.json`, and the user-level `~/.claude/CLAUDE.md` loads as a fallback.  Skills installed here (`~/.config/muse/skills`) shadow foreign personal skills.  Setup checklist: `docs/MUSE-ONBOARDING.md`.


All fleet repositories except `Fleet-OPS` are **public**.  To protect origin infrastructure from direct attacks, scanning, and DDoS, production host IPs, Tailscale IPs, Coolify container/server UUIDs, hardware serials, and secret values must **never** be committed to public repositories or printed to chat/logs.

## Canonical Inventory Location

The inventory is `ATTACK-MAP.md` in the private repo [`Simple-With-Us/Fleet-OPS`](https://github.com/Simple-With-Us/Fleet-OPS/blob/main/ATTACK-MAP.md).

- **Seats with a local clone:**
  Read it from the `Fleet-OPS` integration tree: `~/Code/Fleet-OPS/ATTACK-MAP.md` on the Mac, `$FLEET_CODE_ROOT/Fleet-OPS/ATTACK-MAP.md` on the server.  The integration tree is read-only; never edit it there.

- **Seats without one:**
  A seat with read access to the private repo fetches the file with the relay tool `gr_wf_file_get` (`repo` = `Simple-With-Us/Fleet-OPS`, `path` = `ATTACK-MAP.md`, `ref` = `main`, `identity` = your own seat).
  A seat without access asks a seat that has it, or the owner.  The old Mac relay copy of the map was retired 2026-10-19.

## What Lives in `Fleet-OPS:ATTACK-MAP.md`

1. **Host Topology & IP Addresses:**
   - The production server's public IP, its Tailscale MagicDNS name, and its mesh IP.
   - The Mac workstation's Tailscale IP.
   - The iPhone operator client's Tailscale IP.
   - Retired hosts (do not SSH to or diagnose against them) and transition logs.
   - The values themselves are private deployment inventory: they live in `Fleet-OPS:ATTACK-MAP.md` and the operator's private host inventory, and this pack names where they live rather than carrying them.

2. **Coolify Container & Server UUIDs:**
   - The production server's Coolify server UUID.
   - Application UUIDs for the fleet apps it hosts, such as `Socratic.Trade`, `Congress.Trade`, and `Usage-Monitor`.

3. **Infisical Projects (Pointer Only):**
   - The map does not carry the project table.  It points to `INFISICAL-PROJECTS.md` in the same private repo, the one place that lists every fleet Infisical project with its ID, environments, folders, notes per project and the retired IDs not to use.

4. **Edge & Access Control Rules:**
   - Cloudflare origin isolation rules (blocking non-CF traffic on `:80`/`:443`).
   - SSH `:22` access restricted to Tailscale mesh (`macbook` and `iphone`).
   - Coolify control plane `:8000` bound to Tailscale IP.

5. **Other Inventory:**
   - Canonical fleet app acronyms, the retired Mac port map, the embedding and vector-store endpoints, and registrar notes.
   - Secret file **names** and where each secret lives.  The file holds no secret values and no keys: every credential comes from Infisical.

## Changing the Inventory

Edit `ATTACK-MAP.md` or `INFISICAL-PROJECTS.md` only in your own `Fleet-OPS` lane (`lane new Fleet-OPS <slug>`), and land it by pull request like any other change.  Never edit the integration tree, and never copy a value into a public repo, a chat post or a log while doing it.

## Invariants for Public Repositories

1. **Never Hardcode Infrastructure IDs in Public Repos:**
   Read host IPs, Tailscale names, and Coolify UUIDs from `Fleet-OPS:ATTACK-MAP.md` (or ask a seat with access).  Load tunables through Infisical at process start — never commit literals or teach agents to read ad-hoc process environment variables for infrastructure IDs.

2. **Secrets Handoff Protection:**
   Read credentials only with the consumer's own scoped Infisical service token (the `service-tokens` pack) or the app's own Infisical project, through `scripts/fleet_infisical.py`; the consumer's own scoped service token, read from the consumer's own store, is the authoritative credential for its folder, the environment is never a source for it, the consumer's own store is the only source, the one bootstrap binding a host keeps to reach Infisical is a reader and not a copy of a value, and a hand-set environment value never replaces the reviewed grant; there is no shared reader any more, and an operator reading one value by hand uses the read-only Infisical CLI session.  Do not read process environment variables for secrets, and never `cat`, `grep -E '^[A-Z0-9_]+='`, or log secret values into transcripts.

3. **Mock Data in Tests & Documentation:**
   Use RFC 5737 documentation ranges (`192.0.2.1`, `198.51.100.1`, `203.0.113.1`) and generic mock UUIDs (`mock-app-uuid`, `mock-project-id`) in test fixtures and public rollouts.
