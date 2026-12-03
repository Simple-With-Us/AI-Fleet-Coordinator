# Mac local processes (owner machine)

**The inventory itself is private and is not published in this repository.**  This repository is public, and its policy (see `AGENTS.md`) is to keep private inventory and credentials outside public source and generated assets.  The full inventory — every always-on job, scheduled job, login item and installed helper script on the owner's Mac, with its labels, paths and live state — is maintained only on that Mac, in the private inventory file under the owner's `apps` folder, and mirrored in the Apple Note `⭐️ Background Jobs Master List` (Coding folder, pinned).

Until AFC-429 this page carried a tracked mirror of that private file.  The mirror published hundreds of local paths from the owner's machine, including the paths of credential files, so the mirror was removed.  The private file on the Mac is now the only copy, and the compliance survey's mirror-drift finding (AFC-P16) is closed by there being no mirror.

## The binding rule (unchanged)

- If you create, change, load, bootout or retire a job on the owner's Mac, update the private inventory file and the Apple Note in the same change.
- Never delete a row; mark it Retired.
- Nothing in this repository may republish the inventory's rows, the machine's local paths, or credential file paths.  A public doc that needs to refer to a job names the tracked source in `scripts/` — the plist template, the installer, or the program itself — instead of copying the inventory row.

## How to read the inventory

On the owner's Mac, read the private inventory file.  Its Kind column uses three classes: **Always-on** (supposed to stay up across logout and reboot; if it is down, that is a bug unless the row says Disabled), **Scheduled** (launchd or cron fires it; it is not a long-lived daemon), and **On-demand** (an installed helper an agent runs by hand; it must not linger).
