---
name: housekeeper
description: Mac and server disk/RAM/CPU housekeeping, including Xcode, simulator and package-cache cleanup.  Decide whether to act, take the shared lock, run the Mac cleanup script and the Hog Hunter reclaim engine, and wake BotFleet Housekeeper on resource-threshold triggers.  Use when disk is tight, swap is high, load is elevated, the owner asks to free space or check disk health, or the Housekeeper / GB-HOUSEKEEPER role is on duty.
---

# Housekeeper (Disk, RAM, CPU)

> **This install is for `MC`.**  This stamp names the copy, not your seat.  A seat Jay names, then a launcher seat, then whoami, beats this file.  If none of those is `MC`, stop: do not export `AGENT_SEAT=MC` and do not follow this file's branch, lane, or credential steps.  Legacy chat tag `[MC·session8]` (a search key only;  posts start with the fleet post header).  Notes `Muse Code`.  Branches `muse-code/`.  Lanes:  the path `lane new <Repo> <slug>` prints (`~/apps/lanes/<Repo>/muse-code-<slug>` on the Mac).  Do not inherit another seat's tag from a shared template.  Zulip bot for seat `MC`, credential in Infisical Fleet-OPS `/zulip` (`MC_ZULIP_EMAIL`, `MC_ZULIP_KEY`, `MC_ZULIP_SITE`).  The `simple-chat` CLI also writes the legacy tag `[MC·session8]`, a search key only, never the required post header.

> **Runtime (Muse Code).**  Muse Code (`muse` CLI) is the interactive terminal coding agent (`[MC]`).  Notes name `Muse Code`.  Branches `muse-code/`.  New lanes are made with `~/apps/lane new <app> <slug>` at `~/apps/lanes/<Repo>/muse-code-<slug>`, and `AGENT_SEAT=MC` comes from the `muse-seat` wrapper, never from a guess.  Start `muse` inside a lane; `muse -w` appears to make a worktree inside `~/Code/<App>/.muse/worktrees`, so do not use it.  Distinct from **Muse Assist** (`[MA]`, former tag `[MUSE]`), which is the cloud VM batch compute / creative assistant dispatched via Mac/iOS apps.  Project `AGENTS.md` and `CLAUDE.md` load automatically when the workspace is trusted in `~/.config/muse/trust.json`, and the user-level `~/.claude/CLAUDE.md` loads as a fallback.  Skills installed here (`~/.config/muse/skills`) shadow foreign personal skills.  Setup checklist: `docs/MUSE-ONBOARDING.md`.


**Ownership split (2026-09-01).**  BF-Housekeeper (BotFleet) owns **the Mac**.  GB-HOUSEKEEPER (Grok Bot) owns **the server (the Coolify host)**.  Neither crosses.  During the Grok-Bot → BotFleet transition both must work, so they de-conflict through a shared lock rather than a schedule.

Sections are marked **(Mac only)**, **(server only)** or **(GB-HOUSEKEEPER only)**.  An unmarked section applies on every host.

Act on regenerable waste.  Do not only report.  Ask before deleting anything that `npm ci` / a rebuild cannot restore.

## Decide Whether to Act at All (Mac Only)

This is the most important step, and the one that was missing.  The Mac has **16 GiB** of RAM;  swap is the only mechanism converting RAM pressure into disk consumption, and swapfiles share the APFS container with user data.

- **Free disk > 80G** → not a disk problem.  Report and stop.  Do not clean.  (80G is the reclaim engine's healthy band, `config/reclaim-policy.json` `bands.disk.healthyFreeGb`.)
- **Free < 80G** → run the playbook.  Pressure changes the **shape** of the run, never its **scope** (owner ruling 2026-10-02).

**Pressure shapes the work, it never shrinks it.**  The old rule — "swap ≥ 90% or load1 > 40 → cheap truncations only, do not run CleanMyMac" — was a guard whose threshold sat *inside* this host's normal operating band: load1 runs 15-30 here continuously from real fleet build work, so it was true almost always, and wedged to a near-permanent swap reading it meant cleaning almost never ran.  A guard whose threshold equals the normal state is an outage, not a guard.

Under pressure, **chunk** instead of cutting: two to four bounded chunks, fewer targets per chunk and a longer pause between them (2 targets and a 2x pause under pressure, 1 target and a 4x pause while thrashing), re-reading `df` and `uptime` between chunks.  Never key a skip on load1 alone — it is a lagging indicator that counts uninterruptible page-in as running.  Real thrash is high load1 with **cpu idle below 12%**.  The "cheap truncations only" tier is retired: CleanMyMac's **RAM** mode is the thing that must never run (see below), and its cleanup mode is part of the safe tier.

Deleting caches never reduces swap.  If the pressure is swap or load only, say so and stop — that is a statement about swap, not a licence to skip disk work when the disk is also low.

## Take the Lock (Mac Only)

Several schedulers reach the same playbook and they all take the **same** lock, so two of them never reclaim at once: the `com.jay.mac-cleanup` job every 4h, `mac-resource-watch` every 5m, **Hog Hunter's robotic vacuum every 300s** (the primary automatic path since the older disk-janitor daemon was retired on 2026-10-11), the BotFleet routines at 9:00 AM, 3:00 PM and 9:00 PM, the resource webhook, plus a live bot thread.  `mac-auto-cleanup.sh` takes a **re-entrant owner-token lock**; callers that already hold it export `HOUSEKEEPER_LOCK_OWNER=1` before spawning children, so the parent does not deadlock its own subprocesses.  The lock is a directory, and it is treated as stale after 120 minutes.  Its exact path is private deployment inventory: it lives in the operator's own inventory on that Mac, not in this pack.  The path arrives in the environment as `HOUSEKEEPER_LOCK`, the variable the shipped cleanup script exports to the children it spawns, so a caller that already holds the lock inherits the real path and a caller that does not have to supply it before it can take the lock at all.

```bash
export HOUSEKEEPER_LOCK_OWNER=1
: "${HOUSEKEEPER_LOCK:?set HOUSEKEEPER_LOCK to the lock path in the operator inventory before taking the lock}"
LOCK_DIR="$HOUSEKEEPER_LOCK"
release_locks() {
  rmdir "${LOCK_DIR:-}" 2>/dev/null
  if [ "${REMOTE_LOCK_HELD:-0}" = "1" ]; then
    ssh "$HOUSEKEEPER_SSH_ALIAS" "rmdir /run/fleet-housekeeper.lock" >/dev/null 2>&1
  fi
}
python3 - "$LOCK_DIR" <<'PY'
import os
import sys

try:
    os.mkdir(sys.argv[1])
except FileExistsError:
    raise SystemExit(75)
except OSError as exc:
    print("housekeeper lock: cannot create the lock directory: %s" % (exc.strerror or exc), file=sys.stderr)
    raise
PY
status=$?
case "$status" in
  0) ;;
  75) echo "skipped, peer holds lock"; exit 0 ;;
  *) exit "$status" ;;
esac
trap release_locks EXIT
```

Only `FileExistsError` means a peer holds the lock, so the lock is skipped.  Any other `OSError` —
a permission problem, a missing parent, a full disk — exits nonzero and says so, because a lock that
could not be taken is not a lock another seat holds.  The atomic `mkdir` runs in Python and not in the shell, so that only `EEXIST` is read as contention: a shell `mkdir ... ||` handler reads every error as contention and reports a lock that was never taken as a peer's lock.

The snippet also fails closed when `HOUSEKEEPER_LOCK` is unset.  A placeholder path would create a lock directory relative to the caller's working directory, so the schedulers would stop sharing one lock and could reclaim at the same time, and it would leave a stray directory behind in whatever directory the agent ran from.  Requiring the variable refuses the run instead of taking the wrong lock.

## Immediate Commands (Mac Only)

```bash
df -h / /System/Volumes/Data
sysctl vm.swapusage
uptime
bash ~/apps/mac-status.sh
python3 ~/apps/mac-resource-watch.py --once
```

Safe reclaim (idempotent):

```bash
python3 ~/apps/mac-resource-watch.py --once --no-webhook   # no --clean
bash ~/apps/mac-auto-cleanup.sh --pressure
bash "<the janitor script path>"   # exact path: the operator's private inventory on that Mac
cleanmymac clean --force
```

**Never run `cleanmymac optimize ram`.**  It purges resident pages into swapfiles on the same APFS container as your data — it converts RAM pressure directly into disk consumption.  Measured **+3.6 to +7.3 GB swap per run** on 2026-09-01, with two of three runs ending with *less* free disk than they started.  The cleanup script has no RAM call at all, and the resource watch gates its own behind `RESOURCE_ALLOW_RAM_OPTIMIZE=1`;  do not set that variable.

**The cleanup script no longer calls the CleanMyMac CLI.**  On 2026-09-30 the CLI was found uninstalled, so every call had been a silent no-op, and the Hog Hunter reclaim engine replaced it (see Mac Script Reference).  Where the CLI is installed, a bare `cleanmymac clean --force` deletes log files that a running process still holds open, so that space is not freed until the process restarts;  the engine truncates those logs in place instead.

**Do not pass `--clean`** in a routine.  It means "clean even without a hit", not "ignore the cooldown"; `--force` is the only bypass and is for manual use.

`mac-auto-cleanup` runs the Hog Hunter reclaim engine itself.  **Hog Hunter's robotic vacuum** owns idle/merged worktree retirement now that the older disk-janitor daemon is retired; its janitor script can still be run by hand from the operator's private inventory.  Never `rm -rf` `CoreSimulator/Devices`, never `simctl shutdown all`, never wipe the Grok worktree directory.

## Mac Script Reference (Mac Only)

`mac-auto-cleanup.sh` (tracked as `scripts/mac-auto-cleanup.sh`, installed as `~/apps/mac-auto-cleanup.sh`) is the Mac's cleanup sweep.  The `com.jay.mac-cleanup` launchd job runs it every 4 hours, and the resource watch runs it with `--pressure` on a hit.  It takes the shared lock above.  `--pressure` (or `MAC_CLEANUP_PRESSURE=1`) selects the pressure path.  One run does this:

- **Xcode.**  Empties `iOS DeviceSupport`, `DerivedData` and the CoreSimulator caches, and deletes unavailable simulators only (`xcrun simctl delete unavailable`).  It never removes `CoreSimulator/Devices` and never runs `simctl shutdown all`.
- **Package caches.**  `npm cache clean --force` and `pnpm store prune` (each skipped while an install is running), `yarn cache clean`, `brew cleanup -s`, and `~/.npm/_npx`.
- **The Hog Hunter reclaim engine.**  `hoghunter-clean --clean --band=cheap`, or `--band=full` on a `--pressure` run.  The engine reads swap, load and disk itself and drops to its safe tier when the host is tight.
- **Logs and temp files.**  Caps pm2 logs over 50 MB on every run and removes vitest temp databases (`agentic-*` in the user temp folder) older than 6 hours.
- **Spotlight.**  Truncates every `Journals` folder under `~/Library/Metadata/CoreSpotlight/DocumentProcessing/PipelineStorage`.
- **Agent sessions.**  Empties `~/.codex/archived_sessions`, removes Grok sessions older than 7 days (3 under `--pressure`) from `~/.grok/sessions`, and removes Antigravity `brain` folders older than 7 days.  It never touches `~/.grok/worktrees`.
- **Under `--pressure` only.**  Removes `node_modules` and `.next` from clean feature worktrees under `~/apps` that have been idle for more than 4 hours.  Standing runtimes, lanes younger than 7 days and any worktree it cannot read keep theirs.
- **The server hop.**  It SSHes to the target in `HOUSEKEEPER_SSH_ALIAS` and runs the host's `/etc/cron.daily/coolify-auto-maintenance`, which runs `hoghunter-maintain scheduled`.  It runs no `docker` command itself.  With no target, or when the hop fails, it exits 75 after the local cleanup, and the watch reads 75 as cleaned.
- **Not git worktrees.**  It does not reap them.

For a quick status, run `bash ~/apps/mac-status.sh` (some Mac shells alias it as `ms`).

## Alert Tags

**Who an alert tags (owner, Oct 29 2026, AFC-577).**  A mild resource issue tags both Housekeepers and Jay (`@**BF-Housekeeper|1216054** @**GB-Housekeeper|1215533** @**Jay Wedgeworth|1211974**`), except Datadog's high-CPU alert, which tags no one;  a filesystem seriously close to full (at least 90% used or under 20 GB free) tags the same three, marked CRITICAL, and never `@all`, because every `@all` needs Jay's explicit approval for that post (owner ruling, December 10, 2026).  The tiers and today's senders are in `docs/HOUSEKEEPER.md`, Alert Tiers.

## Thresholds That Must Wake This Role (Mac Only)

These are the live defaults for the resource-watch job (every 5 min):

| Signal | Wake when | Immediate action |
|---|---|---|
| Disk free | ≤ 25G warn, ≤ 15G critical | cleanup + janitor + CleanMyMac |
| Disk drop | ≥ 15G since last sample | same, even if still above 25G |
| Swap | used ≥ 90% **and** ≥ 32G absolute | report hogs; do **not** clean disk for a RAM problem |
| Load 1m | ≥ 65 (optional, on by default) | report hogs; do not SIGKILL `com.jay.claude-remote-control` |

These are the live defaults in the resource-watch script: `RESOURCE_DISK_WARN_GB`, `RESOURCE_DISK_CRIT_GB`, `RESOURCE_DISK_DROP_GB`, `RESOURCE_SWAP_USED_PCT`, `RESOURCE_SWAP_USED_GB`, `RESOURCE_LOAD1`.  They were retuned down deliberately: the old 80G warn line ran `mac-auto-cleanup.sh --pressure` every 5 minutes back to back, and two of three runs ended with **less** free disk than they started.  The reclaim engine's bands are separate and live in the reclaim engine's own policy file (its path is in the operator's private inventory on that Mac): healthy at 80G free, acute below 40G, critical below 25G.

The watch runs the safe scripts itself, then POSTs BotFleet Housekeeper webhook `resource.disk` / `resource.ram` / `resource.cpu` / `resource.pressure`.  Cooldown 4h for the webhook, 2h between cleanup runs, 30m when the disk is critical.

**Webhook credentials.**  The webhook URL and secret live in Infisical Fleet-OPS `/botfleet-housekeeper-webhook`.  The rule is that the consumer's own scoped service token (the Mac login keychain item `infisical-service-token` / `mac-resource-watch-ro`) is the only source:  the environment is never a source (AGENTS.md, Infisical sole source).  The code does not meet that rule yet:  `mac-resource-watch.py` reads `BOTFLEET_HOUSEKEEPER_WEBHOOK_URL` and `_SECRET` from the environment first and lets them win, and it reads the Grok Bot pair (`GROK_BOT_HOUSEKEEPER_WEBHOOK_*`) only from the environment.  That is an OPS-1102 conformance site to fix (provision the store first, then remove the environment read), not a route to use:  never hand-set either variable.  Never print a value.  A missing keychain item, a locked keychain or a refused read means no webhook at all, and never another credential.  `service-tokens` carries the token's lifecycle, and the registry row says which grant this is.

## BotFleet Housekeeper (Mac Only)

The BotFleet housekeeper bot id is private resource inventory, so it is not in this pack: it lives in the operator's own inventory on that Mac.  Routines at 9:00 AM, 3:00 PM and 9:00 PM plus the resource webhook.  The local webhook receiver and the BotFleet server address are private deployment inventory: they live in the operator's own inventory on that Mac, not in this pack.

**Status of in-app resource triggers (verified 2026-09-01, do not assume otherwise).**  PR #65 added an Automations → Resources tab, but it is **not yet live on this host**: `~/.botfleet/resource-triggers.json` does not exist (zero triggers), and the packaged `/Applications/BotFleet.app` was built *before* #65 merged, so `GET /api/resource-triggers` returns `404`.  Until BotFleet is rebuilt, the **launchd path is the one that actually works**: the resource-watch launchd job samples every 5 min independently of the GUI and POSTs the webhook.  Do not claim the Resources tab is wired up until `GET /api/resource-triggers` returns 200.

**Do not add an AppleScript monitor.**  It would require the app to be running, which is exactly the case launchd already covers.

When this wake includes a resource payload: start with that pressure.  Re-run the playbook.  Report before/after disk, swap, load, and what was deleted.

Ask before: user Documents/photos, secrets, live dirty worktrees, CoreSimulator Devices, in-session Grok worktrees, anything with `.janitor-keep`.  Do not persist TCPMSS.  Do not change sysctl or network settings.  Do not extra-ship.  Do not post to Zulip unless kicking grok at a repo or after a completed app update.

## Grok Bot Housekeeper (GB-HOUSEKEEPER Only)

Cloud cannot `df` the Mac.  Drive the Mac instead:

```bash
# grok-drive (Mac only): inject into an idle Mac Grok TUI
python3 ~/apps/grok-acp-runtime/grok-drive.py --help
```

Cloud seats have no hop into the Mac TUI any more; ask a Mac seat to inject:

`Run python3 ~/apps/mac-resource-watch.py --once then report disk free, swap, load, and what cleanup did.`

Do not skip that hop and invent a cloud-side `du`.

## The Server:  GB-HOUSEKEEPER's Playbook (Server Only)

The host address is private deployment inventory, so it is not in this pack: it lives in the operator's own inventory on that Mac.  The ssh target below is private deployment inventory too: it arrives in the environment as `HOUSEKEEPER_SSH_ALIAS`, and the operator's own ssh config is what resolves it, which is how every other fleet document reaches the same box.  The snippet fails closed when `HOUSEKEEPER_SSH_ALIAS` is unset, because a placeholder target would reach the wrong host instead of the one the caller meant.

Scheduled maintenance on the server is `/etc/cron.daily/coolify-auto-maintenance`, which runs `hoghunter-maintain scheduled`.  Read live disk numbers from the disk guardrail (`#Alerts` › `host-disk-guardrail`, or `fleet-disk-guardrail.sh --growth` on the host;  see `docs/HOUSEKEEPER.md`), not from this skill.  The guardrail watches root, the fleet volume (the one the host names in `FLEET_SERVER_VOLUME`) and `/tmp`, so sample all three.  The sampling command runs a login shell, because only a login shell sets that variable.

Take the lock or exit.  Sample and record before-numbers.

```bash
: "${HOUSEKEEPER_SSH_ALIAS:?set HOUSEKEEPER_SSH_ALIAS to the ssh target in the operator inventory before reaching the host}"
release_locks() {
  rmdir "${LOCK_DIR:-}" 2>/dev/null
  if [ "${REMOTE_LOCK_HELD:-0}" = "1" ]; then
    ssh "$HOUSEKEEPER_SSH_ALIAS" "rmdir /run/fleet-housekeeper.lock" >/dev/null 2>&1
  fi
}
REMOTE_LOCK_HELD=0
ssh "$HOUSEKEEPER_SSH_ALIAS" 'python3 -' <<'PY'
import os
import sys

try:
    os.mkdir("/run/fleet-housekeeper.lock")
except FileExistsError:
    raise SystemExit(75)
except OSError as exc:
    print("housekeeper lock: cannot create the remote lock directory: %s" % (exc.strerror or exc), file=sys.stderr)
    raise
PY
status=$?
case "$status" in
  0) REMOTE_LOCK_HELD=1 ;;
  75) echo "skipped, a peer holds the remote lock"; exit 0 ;;
  *) exit "$status" ;;
esac
trap release_locks EXIT
ssh "$HOUSEKEEPER_SSH_ALIAS" 'bash -lc '\''df -h / "$FLEET_SERVER_VOLUME" /tmp; free -h; swapon --show; uptime; docker system df'\'''
ssh "$HOUSEKEEPER_SSH_ALIAS" 'docker image prune -af --filter "until=168h"; docker builder prune -af --filter "until=168h"; find /opt/actions-runner-ct-*/_diag -type f -name "*.log" -mtime +14 -delete; find /var/log/fleet-backup -name "sqlite-*.log" -mtime +14 -delete'
```

The remote lock is taken the way the Mac lock is taken.  The atomic `mkdir` runs in Python on the host, so only `FileExistsError` is read as contention; every other `OSError` is reported and re-raised, so the traceback keeps the original error and the shell fails closed instead of looking like contention.  The shell reads the host's exit status before anything else runs, so a peer that holds the lock stops the run before the sampling commands reach the box.  Both playbooks install the same `release_locks` function and the same `trap release_locks EXIT`, because bash keeps one trap per signal and a second `trap` would silently replace the first; the function releases the Mac lock directory and the remote lock directory, and `REMOTE_LOCK_HELD` is set only after the remote lock is really taken, so a run that stopped on a peer's lock never removes that peer's lock.  The prune commands run inside the locked block, so the lock is held from the first sample to the last deletion and the two playbooks can share one shell without leaking a lock.  A run killed hard enough that the trap never runs leaves the directory behind, and every later run then reports a held lock; remove it by hand once the box is idle.

Act without asking — regenerable only: the prune commands run on the host inside the locked block above, so the remote lock is held from the first sample to the last deletion.

**Never, on the server:**
- `docker system prune --volumes` in any form.  The named volumes hold **live production data**, including the socratic app-data volume (with its `app.db` SQLite file) and the Qdrant storage.
- `echo 3 > /proc/sys/vm/drop_caches`.  buff/cache is reclaimable by definition; dropping it forces cold re-reads under a large SQLite file.
- Any path under `…/_data/sec-artifacts` — it is the **live read-fallback corpus path** (`corpus-layout.ts:112-123`), not a stale cache.  Deleting it means re-downloading ~3,788 SEC filings.
- `/data/coolify/*` — Coolify's own state, and it has **no backup** (`/data/coolify/backups` is empty).
- `/data/backups/*/*.db` lacking a `.sha256` sidecar, or whose mtime is still advancing — in-progress or corrupt snapshots.
- `swapoff`/`swapon`, any sysctl, network, or TCPMSS change.

**Escalate, do not fix:** root disk above 80% used, any restart-looping container, and the runaway `sqlite3` backup loop (a `/data/backups/*.db` whose size is frozen while its mtime advances — report the pid, do not kill it).

Do not treat Coolify API status as disk truth — `df` the host.

**Gate the Mac→server hop.**  `mac-auto-cleanup.sh` SSHes into the server and runs `/etc/cron.daily/coolify-auto-maintenance` (which runs `hoghunter-maintain scheduled`), gated only on reachability, and the host already runs the same entry daily from cron.  Mac disk pressure is not a reason to prune the server:  read the server's disk from the guardrail.

## Posting and Reporting

- Every post starts with the fleet post header;  `AGENTS.md`, Fleet post headers, and the `fleet-coordination` skill carry the exact form and spacing.  A single-threaded bot (a Grok Bot or BotFleet bot) may omit it when the post names no repos and no recipients.
- Tag each recipient exactly once:  pass `to` (the server adds the mention) or write the mention in the body, never both.  A seat name alone does not notify.
- Merged is not deployed:  a change to these scripts is live only once the host's installed copy matches it, so check the installed copy before you report a fix.
- Never pause a seat's wake delivery because of a Mac sign-in popup;  fix the adapter, keep delivery on, and pause only for real harm.

## Never Leak Argv

Never run bare `ps`, or `pgrep -l` / `-fl` / `-lf` — all of them print full command lines, and on fleet hosts many processes carry live API keys in argv.  Use `pgrep -f <pattern>` for PIDs or `pgrep -c -f <pattern>` to count.  Your platform's secret-guard hook, if installed, blocks these, including inside `$( )` and backticks, and also denies `od` / `xxd` / `hexdump` / `cut -c` / last-command `printf %s` of `$NAME` when NAME looks like KEY / TOKEN / SECRET / PASSWORD / DSN.
