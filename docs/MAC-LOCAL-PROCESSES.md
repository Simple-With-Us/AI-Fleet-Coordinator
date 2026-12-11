# Mac local processes (owner machine)

**The inventory itself is private and is not published in this repository.**  This repository is public, and its policy (see `AGENTS.md`) is to keep private inventory and credentials outside public source and generated assets.  The full inventory — every always-on job, scheduled job, login item and installed helper script on the owner's Mac, with its labels, paths and live state — is maintained only on that Mac, in the private inventory file under the owner's `apps` folder, and mirrored in the Apple Note `⭐️ Background Jobs Master List` (Coding folder, pinned).

Until AFC-429 this page carried a tracked mirror of that private file.  The mirror published hundreds of local paths from the owner's machine, including the paths of credential files, so the mirror was removed from the current tree.  The private file on the Mac is now the only live copy, and the compliance survey's mirror-drift finding (AFC-P16) is closed by there being no mirror.  The removed mirror's contents remain in this repository's public Git history and may remain in published copies of it: removing the file from the current tree does not rewrite that history, and any history rewrite, or any credential rotation or re-scoping the historical exposure warrants, is an owner decision that has not been taken here.  No secret values were ever in the mirror — it carried paths and file names only — and the secrets folder it named was already retired (AFC-359).

## The binding rule (unchanged)

- If you create, change, load, bootout or retire a job on the owner's Mac, update the private inventory file and the Apple Note in the same change.
- Never delete a row; mark it Retired.
- Nothing in this repository may republish the inventory's rows, the machine's local paths, or credential file paths.  A public doc that needs to refer to a job names the tracked source in `scripts/` — the plist template, the installer, or the program itself — instead of copying the inventory row.

## Headless Mac jobs and Infisical

A Mac job that runs headless (a launchd job, a background agent, an ssh command) must never depend on the Infisical CLI session.

The Infisical CLI keeps its session token in the owner's login keychain, and the keychain is locked to non-GUI callers.  A headless CLI therefore cannot read its own session, falls back to attempting a sign-in, and leaves the owner with a repeated sign-in prompt that no human asked for.  The symptom is the CLI's own error:

```
error: failed to fetch credentials from keyring because [err=something went wrong, failed to retrieve value from system keyring [error=exit status 36]]
```

`security find-generic-password` answers exit 36 (`errSecInteractionNotAllowed`) in a non-interactive context.

The rule is that a headless job carries its own scoped, read-only Infisical service token and passes it in `INFISICAL_TOKEN`, and the reader it uses is the shared REST client, so the keychain is never touched and the CLI session is never used.  The approved source is the scoped read: a credential that merely happens to be in the job's environment is a fallback, used only when the scoped read returns nothing, because an unapproved transport copy must never override the approved value.  A headless job that cannot get its own token fails closed with a message that names the missing variable and the supported way to provide it; the message must not point a human at the Infisical CLI, because that is the nag this rule exists to stop.

One tracked example: the Socratic-Trade provider knob sync, `Simple-With-Us/Socratic-Trade` `scripts/sync-provider-knobs.sh` and `scripts/com.jay.provider-knob-sync.plist`.  Its private inventory row lives on the Mac only, with the Mac's own inventory file and the Apple Note.

## How to read the inventory

On the owner's Mac, read the private inventory file.  Its Kind column uses three classes: **Always-on** (supposed to stay up across logout and reboot; if it is down, that is a bug unless the row says Disabled), **Scheduled** (launchd or cron fires it; it is not a long-lived daemon), and **On-demand** (an installed helper an agent runs by hand; it must not linger).
