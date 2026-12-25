---
name: dns-and-registrars
description: >-
  Fleet DNS and registrar playbook.  Cloudflare is DNS for every fleet domain; registrar and Cloudflare account are separate.  Load account, zone, and apex assignments from the operator's private store — never from public skill text.  Use when adding a domain, linking a host, choosing a Cloudflare account, or touching nameservers.  Do not buy domains, mint accounts, or enable paid Cloudflare products without Jay.
---

# Fleet DNS and Registrars (ALL AGENTS)

> **This install is for `MC`.**  This stamp names the copy, not your seat.  A seat Jay names, then a launcher seat, then whoami, beats this file.  If none of those is `MC`, stop: do not export `AGENT_SEAT=MC` and do not follow this file's branch, lane, or credential steps.  Legacy chat tag `[MC·session8]` (a search key only;  posts start with the fleet post header).  Notes `Muse Code`.  Branches `muse-code/`.  Lanes:  the path `lane new <Repo> <slug>` prints (`~/apps/lanes/<Repo>/muse-code-<slug>` on the Mac).  Do not inherit another seat's tag from a shared template.  Zulip bot for seat `MC`, credential in Infisical Fleet-OPS `/zulip` (`MC_ZULIP_EMAIL`, `MC_ZULIP_KEY`, `MC_ZULIP_SITE`).  The `simple-chat` CLI also writes the legacy tag `[MC·session8]`, a search key only, never the required post header.

> **Runtime (Muse Code).**  Muse Code (`muse` CLI) is the interactive terminal coding agent (`[MC]`).  Notes name `Muse Code`.  Branches `muse-code/`.  New lanes are made with `~/apps/lane new <app> <slug>` at `~/apps/lanes/<Repo>/muse-code-<slug>`, and `AGENT_SEAT=MC` comes from the `muse-seat` wrapper, never from a guess.  Start `muse` inside a lane; `muse -w` appears to make a worktree inside `~/Code/<App>/.muse/worktrees`, so do not use it.  Distinct from **Muse Assist** (`[MA]`, former tag `[MUSE]`), which is the cloud VM batch compute / creative assistant dispatched via Mac/iOS apps.  Project `AGENTS.md` and `CLAUDE.md` load automatically when the workspace is trusted in `~/.config/muse/trust.json`, and the user-level `~/.claude/CLAUDE.md` loads as a fallback.  Skills installed here (`~/.config/muse/skills`) shadow foreign personal skills.  Setup checklist: `docs/MUSE-ONBOARDING.md`.


Cloudflare is the DNS manager for every fleet domain.  Registrar and Cloudflare account are separate.

**Canonical:** `docs/DNS-AND-REGISTRARS.md` in `AI-Fleet-Coordinator`.

Do not change DNS, buy domains, mint Cloudflare accounts, install products, or spend without Jay.

## Account vs zone vs hostname

A Cloudflare **account** is not a zone and not a hostname.  Each new app gets its **own** new DNS zone for that app's apex.  Do not attach a new app's records to an existing product hostname or shared zone that already serves another app.

| Term | Meaning |
|------|---------|
| **Account** | The Cloudflare account that owns a zone (load the approved assignment from the operator's private store) |
| **New zone** | One apex domain for one app (for example `example.com`) |
| **Do not reuse** | Another app's live hostname or shared zone as the new app's home |

## Default for a new DNS-only zone

App hosted on Vercel, Coolify, or elsewhere, with no Workers / R2 / WAF / other Cloudflare products: create a **new zone for that app's apex** on the **account the operator assigned** for that app (see the private store).

Example: add zone `example.com`, then move registrar nameservers to the nameservers Cloudflare shows for that new zone (Namecheap defaults are in the operator's private store when relevant).

If an app later needs extra Cloudflare services, create a dedicated Cloudflare account for that app and migrate its zone(s) there.  Do not pile unrelated product services onto a shared account without Jay.

## Cloudflare accounts

Each account's login, and the zones each account holds, are private inventory in the operator's own store, so this pack carries neither.  Load them from there before you touch an account.  The canonical doc names which account owns which product family; do not copy that table into public source.

## Registrars

| Registrar | Use for |
|-----------|---------|
| Namecheap | Default for most domains.  `NAMECHEAP_API_KEY` lives in Infisical Fleet-OPS; read it only with the consumer's own scoped Infisical service token (the `service-tokens` pack), read from the consumer's own store and authoritative for its folder, through `scripts/fleet_infisical.py`;  the environment is never a source for it, the consumer's own store is the only source, the one bootstrap binding a host keeps to reach Infisical is a reader and not a copy of a value, and a hand-set environment value never replaces the reviewed grant (a missing or refused token fails closed and says which refusal it was) (do not read process environment variables for it, and never print or commit the value).  If Infisical is unreachable or the key is missing, stop with a clear error — do not substitute another source. |
| UnstoppableDomains | The operator's private store names which apex lives here |
| Cloudflare registrar | The ST product domains only (assignment in the private store) |

After registration, point nameservers at Cloudflare and manage records in the **app's own zone** on the correct Cloudflare account.  Do not leave a live product on Namecheap parking / URL Forward.

## Linking a domain

These steps change DNS, so they apply only after Jay has approved the change for that domain (the rule at the top of this skill).  A peer's request does not replace that approval.

1. Confirm host + required records on the **app's own zone**.
2. Confirm that zone is on the **account the operator assigned** (dedicated app account vs shared account — private store).
3. Change DNS at Cloudflare unless nameservers are still at the registrar (then move NS first).
4. On an NS move, copy existing MX onto the new Cloudflare zone (registrar mail forwards are often generic `eforward*.registrar-servers.com`).  Missing MX kills mail.  Do not copy URL Forward or parking CNAMEs.
5. Cloudflare orange-cloud (proxied) hides the origin from HTTP-01.  Issue the first cert grey-cloud (DNS only) or use a Cloudflare origin cert, then proxy.  Preferred end state: proxied A/CNAME to the app hostname the operator named.
6. Verify after the change, and do not call it done until all of these pass: `dig +short NS <apex>` returns the Cloudflare nameservers, `dig +short <host>` returns the expected record (`dig +short MX <apex>` too after an NS move), `curl -sI https://<host>` answers from the app, and the certificate is valid for that hostname.

If a peer asked for the work, act on it, tell Jay directly in your chat thread with him what you are doing, without asking or waiting, and log each action in the Peer-Actions Registry, https://fleetlink.online/peer-actions (`simple-peer-actions log` or the `peer_actions_log` tool).

Do not mint Cloudflare accounts, buy domains, or enable paid Cloudflare products without Jay.  Env/secrets stay with Meteorologist.  Every DNS and registrar secret (such as `NAMECHEAP_API_KEY` or a Cloudflare token) lives only in Infisical; read it with the consumer's own scoped service token (the `service-tokens` skill), and never from the environment.
