# TestFlight freshness deploy check

Owner request, Sat, Oct 17, 2026:  bring every TestFlight app up to date, add deploy checks,
and make the apps update automatically from now on.  Linear AFC-341.  The skill and docs side
(the deploy-verify iOS section) is AFC-340.

One shared check answers one question for every fleet app:  **does the newest processed
TestFlight build contain the newest `main` commit that touches the app's native tree?**  With
`--ship-behind` it also starts the app's own ship workflow when the answer is no, under the
fleet's TestFlight guards.

## Files

| File | What it is |
|---|---|
| `scripts/ios-fleet/ios_testflight_freshness.mjs` | The check, the remedy and the alerts.  Node, no dependencies. |
| `scripts/ios-fleet/testflight_github_service.mjs` | Dedicated App adapter. Uses the isolated resolver below, not a PEM file. |
| `scripts/ios-fleet/testflight_infisical_key.mjs` | Fixed isolated Infisical GitHub-key resolver, login-keychain reader only. |
| `scripts/ios-fleet/testflight_dispatch_reconcile.mjs` | Exact intent inspection and explicit approved resolution audit. Never retries POST. |
| `scripts/ios-fleet/testflight-apps.json` | The registry:  one row per App Store Connect record.  **Edit this** when an app, a repo path, a ship workflow or a compile check changes. |
| `scripts/ios-fleet/ios_testflight_freshness.test.mjs` | Tests (`node --test`, everything stubbed, run in CI). |
| `scripts/ios-fleet/build_number_audit.mjs` | Read-only build-number audit (AFC-675):  checks the standing build ruling (builds numbered by their own run time in YYYYMMDDHHMM Central form, marketing `0.1.0` / CT `1.1.2`).  Default scope is each app's **current** train only;  `--json`;  `--strict` exits non-zero on findings;  `--all-history` includes retired trains. |
| `scripts/ios-fleet/build_number_audit.test.mjs` | Audit tests (`node --test`, ASC stubbed). |
| `scripts/ios-fleet/install-testflight-freshness.sh` | Copies the check, service adapter, isolated GitHub-key resolver, reconciliation utility, scoped ASC helper and registry. Files-only by default; --activate is explicit and prohibited until release blockers clear. |
| `scripts/launchd/com.jay.ios-testflight-freshness.plist` | The LaunchAgent:  every two hours at :20. |

`~/apps/ios-fleet` stays the install target, as for the rest of the fleet's TestFlight tooling.
The check calls `~/apps/ios-fleet/asc-api.mjs` for App Store Connect and `~/apps/ios-fleet/build-window.sh` for the build window.  Set `IOS_FLEET_DIR` to point both somewhere else.  The check resolves the App Store Connect key itself before it starts a child, and it never echoes `asc-api.mjs` stderr, because a crash there can name a key path.

## Credentials (AFC-606)

Freshness reads use one owned Infisical service token.  The grant must be exactly Fleet-OPS `prod` `/asc` with permission `read`.  The check asks Infisical for that token's own metadata and continues only when the grant matches.  It then reads `ASC_KEY_ID`, `ASC_ISSUER_ID` and `ASC_KEY_P8` from that folder and passes those three values to each `asc-api.mjs` child.  The service token itself is not passed to the child.

The binding is one of these, and a chosen home that fails does not fall through to the next:

- `IOS_TF_FRESHNESS_INFISICAL_TOKEN` in the process environment.
- A mode `0600` or `0400` file named by `IOS_TF_FRESHNESS_INFISICAL_TOKEN_FILE`.
- The login-keychain item whose service is `infisical-service-token` and whose account is `ios-testflight-freshness-ro`.  This is the home the LaunchAgent uses, because the plist does not carry a secret.

Every binding holds the same scoped grant for `prod:/asc`.  The process-environment binding is a copy of the token the host synced from Infisical, never a different or broader credential, and the read's own scope check still decides whether any token may read the folder at all.

The Fleet-OPS project id comes from `INFISICAL_FLEET_OPS_PROJECT_ID` or the first line of `~/.simple-tools/fleet-ops-project-id`.  That file holds a UUID, not a credential.

A missing binding, a token that is not that exact read-only grant, an expired token, or a row that does not prove `prod:/asc` exits 2 with a message that names the binding and never a value.  The check does not call a shared reader, does not read a legacy key folder, and does not use a machine identity or universal-auth.

The scoped `ios-testflight-freshness-ro` service token is the only credential source for this check.  There is no legacy opt-in:  the installed `asc-api.mjs` never runs with its own fallback, so environment `ASC_*` values, a standalone reader's `/asc` and a legacy key folder are never read.  The build-number audit uses the same `makeDeps().asc` path, so it follows the same rule.

Token creation and storage require separately verified owner authority, not this document.  This repository does not mint it.  Suggested registry name: `ios-testflight-freshness-ro`.  One project, environment `prod`, folder `/asc`, access read, with an expiry.  On the Mac, the login-keychain item above is the binding the scheduled job reads.

## Commands

```bash
node ~/apps/ios-fleet/ios_testflight_freshness.mjs                  # table for every app
node ~/apps/ios-fleet/ios_testflight_freshness.mjs --app botfleet   # one app
node ~/apps/ios-fleet/ios_testflight_freshness.mjs --repo BotFleet  # every app a repo ships
node ~/apps/ios-fleet/ios_testflight_freshness.mjs --json           # machine readable report
node ~/apps/ios-fleet/ios_testflight_freshness.mjs --ship-behind --dry-run   # the catch-up plan, sends nothing
node ~/apps/ios-fleet/ios_testflight_freshness.mjs --ship-behind --alert     # what the LaunchAgent runs
```

From a lane, `node scripts/ios-fleet/ios_testflight_freshness.mjs` works the same way (it finds
`asc-api.mjs` in `~/apps/ios-fleet`).  A full run takes about 20 seconds.

Every App Store Connect call is one `asc-api.mjs` child.  The scoped token is verified once per run, and each child receives the three `ASC_*` values instead of signing in again.  The check runs at most two
children at once, retries a child once when its failure is transient (killed by its 120 second
timeout, marked by the child as a transport failure — its request or the response stream
failed before an HTTP status existed — or an App Store Connect 429 or 5xx answer;  the
2026-12-27 codecaps `/v1/builds` read failed as a transport failure and failed the whole
check before this retry existed), and stops spawning
after three kills in a row.  A report line that says `asc-api.mjs killed by SIGTERM after the 120s
timeout, host load N` means the Mac was overloaded (the 2026-10-20 2:20pm and 4:20pm runs failed
this way at load 100 to 200 with memory thrashing), not that App Store Connect or the credentials
are wrong:  find what is saturating the Mac (`top -o cpu`, the Housekeeper) and re-run.  A real credential problem reads `HTTP 401`, or exit 2 from the scoped binding.  Before 2026-10-20 a killed child was printed as `asc-api.mjs exit ?`.

Exit codes:  **0** every checked app is current;  **1** something is behind, or a catch-up ship is
still running or processing;  **2** the check itself failed (App Store Connect or GitHub
unreachable, an unknown `--app`, a registry row that matches no commit, or a missing or unverified scoped binding).

A full run also writes the report to `~/.cache/ios-fleet/freshness-last.json`.

## How "shipped" is decided

App Store Connect never records a git sha, so the check reconstructs it:

1. **The ship run.**  The build number is the repo commit count, so a current build carries no cut
   time.  The ship workflow run whose start-to-end window contains the upload is the run that
   uploaded the build, and its `head_sha` is the shipped source.  The run's conclusion is ignored on
   purpose:  most green ship runs are gate skips that upload nothing, and BotFleet 1.0.113 was
   uploaded by a run that went red afterwards.  A build uploaded under the retired scheme still
   carries a 12-digit UTC stamp, and those are correlated by their cut time instead.
2. **The state file** `~/.cache/ios-fleet/last-ship-<app>.txt`, when its time matches the upload.
   Hosted runners do not write it here, so this mostly covers local ships.
3. **Time**, labelled `time` in the output:  the build's upload time against the commit time.

Containment uses the compare API:  `ahead` or `identical` from the newest native commit to the
shipped sha means current.  The table's SHIPPED column says which source was used.

## External beta groups (AFC-434)

The build-level check alone cannot see what testers install from a public link or an external
group.  For each app the check also reads App Store Connect **external** beta groups
(`GET /v1/apps/{id}/betaGroups`, then skips rows with `isInternalGroup` on the client — the
relationship endpoint rejects `filter[isInternalGroup]`), then for each group the newest assigned
build (`GET /v1/builds?filter[betaGroups]={id}&sort=-uploadedDate`; an empty result means no builds
and skips the relationship), with a fields-only relationship fallback when the filter call fails),
the tester count, and whether the public link is enabled.  Read-only:  it never changes groups,
builds in a group, or testers.  If this extra lookup fails for one app, the build-level result is
kept and `externalGroupsWarning` names the error.

Each app row in `--json` carries an **`externalGroups`** array (empty when there are no external
groups).  Each element has `name`, `id`, `newestBuild` (same shape as `testflight`), `testerCount`,
and `publicLinkEnabled`, plus `newestBuildKnown` / `testerCountKnown` (false when that leg failed).
`testerCount` is `null` when the tester lookup failed, not zero.  When a group is wrong, `findings`
lists `staleBuild`, `noBuilds`, and/or `noTesters` only on successful lookups;  a partial failure
is `lookupUnknown` (warning only, does not flip the app to `behind`).  A failed lookup for one group
sets that row's `lookupWarning` without clearing the rest.

The app is **`behind`** (same exit class as code staleness) when any external group's newest build
is older than the app's newest **VALID** processed build, when a group has **no builds**, or when a
group has **zero testers**.  The NOTE column and `reason` string name the groups.  When the
build-level check was `current` and only external groups caused `behind`, the JSON row sets
`externalGroupsOnly: true` and `behindReason: "externalGroups"`.  `--ship-behind` does **not**
dispatch a catch-up ship in that case (remedy `blocked`), because uploading a new build does not add
testers or assign builds to a group.  When the app was already behind on native code, external
group issues are appended to `reason` and normal auto-remedy still applies.  The existing build-level
fields are unchanged; consumers that ignore `externalGroups` keep working.

## Internal tester landing (AFC-753)

A VALID processing state is not a completed landing until an internal tester can install that build.  For each app the check reads the same beta-group list and keeps the rows the external check skips (`isInternalGroup`).  The external path is unchanged.  For each internal group it records whether the app's current VALID build is assigned (`GET /v1/builds?filter[betaGroups]={id}`, the same read the external check uses) and whether that group has a reachable tester count.  Read-only: it never changes groups, builds, or testers.  If this extra lookup fails for one app, the build-level result is kept and `internalLandingWarning` names the error.

Each app row in `--json` carries **`internalLanding`**.  `installable` is `true` when some internal group contains the VALID build and has at least one tester, `false` only when every internal group is proven unable to install that build, and `null` when any group is still unreadable and none is proven installable (including when the app lists no internal group).  Each group has `name`, `id`, `assigned`, `assignedKnown`, `testerCount`, and `testerCountKnown`.  `testerCount` is `null` when the count could not be read, not zero.  Findings are `notAssigned` (the VALID build is not in the group), `noTesters` (the count is zero), and `lookupUnknown` (assignment or the count could not be read).  A known miss is still recorded when the other lookup failed.  A partial failure sets that row's `lookupWarning`.  `lookupUnknown` does not by itself mark the app behind.

When the build-level check was `current` and every internal group is proven to omit the VALID build or to have zero testers, the row becomes **`behind`** with `internalLandingOnly: true` and `behindReason: "internalLanding"`.  `--ship-behind` does **not** dispatch in that case (remedy `blocked`), because a ship cannot fix group membership.  An unreadable count stays a finding on the group and leaves a code-current app `current`.  When the app was already behind on native code, the internal finding is appended to `reason` and normal auto-remedy still applies.  Existing fields, including `externalGroups`, stay in place.

## Statuses

| Status | Meaning |
|---|---|
| `current` | The newest processed build contains the newest native commit, and no listed internal group is known to block install of that build. |
| `BEHIND` | It does not.  The NOTE column says which commit is missing and what the remedy decided. |
| `SHIPPING` | A ship run that contains the commit is queued or running, and started under 3 hours ago (`inflightMaxHours`).  An older run counts as stuck:  the app shows `BEHIND`, the NOTE links the stuck run, and it no longer holds back other apps. |
| `PROCESSING` | An upload after the commit is still processing in App Store Connect. |
| `NO-BUILD` | The App Store Connect record has no TestFlight build at all. |
| `EXPIRED` | Every build has expired. |
| `skipped` | Listed in the registry with a `skip` reason (the Mac apps that ship through Sparkle or GitHub releases). |
| `ERROR` | The check could not evaluate this app.  Counts toward exit 2. |

The COMPILE column is the app's iOS compile check (`compileCheck` in the registry) on main HEAD,
or on the newest native commit when main HEAD has none because of a path filter.  `pending` and
`unknown` are not green.  GATE is `open` once 2.5 hours have passed since the app's last upload,
measured from App Store Connect.  Apps in App Store Connect that the registry does not list are
named under the table, so a new app cannot go unchecked.

## The automatic remedy (`--ship-behind`)

For each app that is behind, oldest gap first, the check runs the app's **own** ship workflow
with the dedicated TestFlight GitHub App installation and the workflow dispatch API on main (plus the registry's inputs, for example upload=true for Hog Hunter).  It never runs
`xcodebuild` here, never passes `--force-ship`, never sets `IOS_TF_MIN_INTERVAL_SEC`, and never
runs an App Store GM workflow.  Every one of these must hold, or the app is reported
`blocked` or `deferred` with the reason:

1. `autoRemedy` is on for the app (the registry refuses to load when an app with `autoRemedy` on names no `compileCheck`), and its ship workflow exists and is `active` (a
   `disabled_manually` workflow is the owner's switch;  it is reported, never re-enabled).
2. The compile check on main is green.  A ship job gated on a repo variable (`ship.enabledVar`, Hog Hunter's `HH_IOS_TESTFLIGHT_ENABLED`) is only dispatched while that variable is `true`;  otherwise the dispatch would be a skipped job that uploads nothing.
3. 2.5 hours have passed since the app's last upload.  The check enforces the documented fleet
   gate itself, because ContactLogo does not ship through `ship-testflight.sh`.  Hog Hunter does (HH-157), and its `paths` here are the same exact files as its workflow's push filter.
4. The app has not already been dispatched for this main HEAD.  A ship that keeps failing is
   tried once per HEAD, not every two hours;  a new main commit re-arms it.  (The same-HEAD skip
   inside `ship-testflight.sh` still applies on the runner.)
5. `build-window.sh <app>` does not say `background`.  The LaunchAgent fires at :20, inside
   Socratic Trade's X:15-X:45 window.
6. No ship run of any registry app is queued or running, even when `--app` narrowed the check.  A run older than 3 hours is stuck and does not count.
7. At most `--max-ships` (default 1) dispatches per run.

`--dry-run` prints the plan (`would-dispatch` and the exact command) and writes nothing.

## Alerts (`--alert`)

The check posts through the dedicated TestFlight alert service binding to the fixed Zulip `#Work-In-Progress`, topic `AFC testflight-freshness`. It does not use an agent seat or user identity. Existing failure-alert deduplication applies to dispatch uncertainty and token cleanup failures as well.

- an app the check has seen behind, without a break, for **more than 6 hours**:  by then the
  catch-up ship has had its chance, or the line says why it could not run (pipeline disabled,
  compile red, manual only, a ship run that looks stuck, or a catch-up that was dispatched and never landed).  A catch-up gets 3 hours (`remedyLandHours`) to archive, upload and process before an alert may call it a failure, so the run that dispatches it never alerts about it;
- the check itself failing (exit 2).

Never spam:  one digest post per run, at most one post per app per 6 hours, and never twice for
the same commit and reason.  A disabled pipeline therefore alerts once per new native commit,
not every run.  A failed post does not change the exit code;  its stamps are rolled back so the
next run retries.  State lives in `~/.cache/ios-fleet/freshness-state.json` (mode 600, written
atomically), and a lock directory beside it keeps two mutating runs apart.

## Where it runs, and why there

A Mac LaunchAgent, `com.jay.ios-testflight-freshness`, every two hours at :20 (scheduled, not
always-on;  registered in `MAC-LOCAL-PROCESSES.md`).  It needs the scoped binding described above (the login-keychain item, plus the Fleet-OPS project id the Mac already uses for other Infisical reads).  Until that binding exists the job exits 2.  It does not fall back to a shared reader's `/asc`.  GitHub runtime calls use the dedicated App and installation pinned in `testflight_github_service.mjs`. The GitHub installation can use All or Selected repositories. Each call still asks for a token limited to exactly its configured repository and required permissions, rejects a response that does not prove those limits, and revokes the token. Freshness errors name the failing stage, including installation checks, token issuance or scope verification, and the repository request. A token issuance failure does not by itself establish that a repository is inaccessible. If the repository read or token verification fails and revocation also fails, the report shows both fixed labels. If the local GitHub request budget expires before a request starts, the report names budget exhaustion instead of a GitHub failure. The GitHub key resolver uses only login-keychain service `infisical-service-token`, account `ios-testflight-github-ro`. It requires an exact read-only Fleet-OPS Production `/testflight-github` token with future finite expiry, then retrieves only `GH_APP_SWU_TESTFLIGHT_PRIVATE_KEY` into an RSA KeyObject in memory. No local PEM file, environment token, inherited agent credential or Jay GitHub CLI fallback exists. The folder must be an isolated root sibling, not nested under another token's granted folder. Do not add nested folders or imports/references. The adapter resolves once per run-scoped instance, including failed resolution, rather than issuing Infisical requests for every GitHub call. App/install validation and per-repository GitHub token mint/revoke remain per call.

Source qualification is not live acceptance. Before use, verify the actual issued token metadata, exact-path behavior (the legacy single-scope API pins parent/sibling/descendant requests to the allowed returned path; the resolver must reject mismatched returned metadata), immediate registry row and GUI LaunchAgent keychain ACL, then dedicated App read/mint/revoke. A token whose name merely resembles the planned reader is not evidence. Key possession remains owner-confirmed, never regenerated or collected in chat. No activation before these conditions clear.

The original key and safe native capture path were established before the isolated reader was issued. Engineering lifecycle choice: one-year finite token with actual issued expiry recorded in the Fleet Reference sheet, and a pre-expiry operational check 14 days before expiry. That checkpoint was created against the actual issued expiry, 2027-11-20T21:59:03.066Z. It must report to the owner through the normal task owner and prepare scope-preserving renewal under current grants; it must not regenerate the App key or silently accept expiry. Confirm the deployed alert binding separately. The checkpoint is an operational requirement, not a claim the current source emits pre-expiry alerts or that Jay chose one year. Existing registered non-expiring tokens are not converted by this change.

Each logical GitHub read currently performs app metadata, installation metadata, one-repo token mint, data read, token revoke. Five requests, no hidden retry or broad shared token. A shared8minute GitHub budget caps new external calls; per-request cap30seconds and cleanup cap10seconds. Consumer external work has a10minute budget and remaining-time child limits. These are source-enforced external-I/O budgets, not a hard process watchdog or live timing measurement. Existing schedule is2hourly at :20 with no RunAtLoad; state-lock stale reclaim is30minutes. Qualify installed exact bytes, real request volume, worst-case cadence and lock before activation.

## Dispatch evidence and reconciliation

Dispatch sends return_run_details=true using documented API2026-03-10. A successful response retains an exact returned run ID when supplied; token-revoke failure is reported independently without erasing dispatch acceptance. Before any POST, a UUID intent with repo/workflow/ref/head/time is written durably. Every non-definitive HTTP status or transport outcome is never automatically retried. Explicit400/401/403/404/422 rejection is not recorded as an accepted ship.

A no-ID unknown is reconciliation-required. It remains a visible serial-safety hold even if a later check is current or main advances. A workflow list or elapsed window cannot prove non-delivery, and a similar run cannot prove attribution. Use the installed reconciliation utility's inspect command with the affected app key. Exact ID inspection requires repository, workflow path, ref, event, head SHA and ID to match. Head movement or any mismatch remains explicit, never a timing heuristic.

An operator may record a resolution only AFTER recovering the owner's actual explicit disposition and verifying its evidence. The record command takes a JSON decision file with app, exact nonempty intentId, disposition confirmed-rejected or confirmed-completed, nonempty evidenceRef and ownerApprovalRef. Reference strings alone are not permission. It takes the normal lock, rejects stale or legacy missing-ID intents, atomically saves full resolution history, and never dispatches/retries/cancels. Confirmed rejection clears that intent; confirmed completion retains same-head acceptance dedupe. Missing-ID legacy state requires source-reviewed recovery, not undefined identifiers or hand edits. No new reconciliation approval is inferred from engineering scope.

Official response semantics: https://github.blog/changelog/2026-02-19-workflow-dispatch-api-now-returns-run-ids/ and https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event .

## Post-merge deploy check

After a merge that touches an app's native tree, the deploy is verified when
`node ~/apps/ios-fleet/ios_testflight_freshness.mjs --app <key>` (or `--repo <Repo>`) exits 0.
`SHIPPING` or `PROCESSING` means wait and re-run;  `BEHIND` means read the NOTE:  the ship run,
the runner, the rate gate, or the compile check.  The post-merge check is report-only:  it is not
run with `--ship-behind`, because the LaunchAgent owns catch-up ships and the pr-sweep deploy
rules forbid an iOS ship from a sweep.

## Install

From an AI-Fleet-Coordinator lane at origin/main:

```bash
bash scripts/ios-fleet/install-testflight-freshness.sh --dry-run
bash scripts/ios-fleet/install-testflight-freshness.sh --no-launchd
```

Preparation only: do not use --activate or load the job while service-key custody, exact installed identity and runtime gates remain unresolved. Default installation (also --no-launchd) copies code only, does not authorize creating a key or activation. Installer includes the service-auth and reconciliation modules. These commands are not deployment authorization; installation and activation require the separate installed runtime acceptance.

Before any writes, the installer refuses if an existing shared service_zulip.py, simple_tools/secretscan.py or fleet-apps.json differs from source or is a symlink. The one exception is the exact already-installed scanner SHA256 c8111e98b1d897fe6b27ddf817814d7a72726271eec12245f9e6d165575380e9. Independent source and scan probes qualified it as stricter/equal for freshness scan() usage with the same signature; it is preserved unchanged, not copied over. Every other differing or symlinked scanner refuses before writes. Scanner upgrade is a separate reviewed task, never a freshness side effect.

It keeps a replaced file as `<file>.bak-freshness-<stamp>`.  Logs:
`~/Library/Logs/ios-testflight-freshness.log` and `.err.log`.

## First real run (Sat, Oct 17, 2026, 7:37pm)

3 current (Socratic Trade 1.0.111, BotFleet 1.0.113, Hog Hunter 1.0.6), 2 shipping (Usage
Monitor Client and Local, a ship run in flight), 7 behind, 2 skipped (ContactLogo for Mac,
BotFleet for Mac), every App Store Connect app mapped.  Behind:  Congress.Trade 1.0.235 and
DealDex 1.0.316 (both `ios-ship.yml` disabled_manually), ContactLogo 1.0.3, Clutch.Codes 1.0.3,
CodeCaps 0.1.84, FleetLink 2.0.0, and CodeCaps for Mac 0.1.12 (manual-only workflow).  The dry
run deferred every catch-up because the Usage Monitor ship was in flight:  one ship at a time.

## Known gaps the check reports but does not fix

- `ios-ship.yml` is `disabled_manually` in Congress.Trade and DealDex.  Re-enabling is the
  owner's call;  until then those apps alert once per new native commit.
- DealDex has no iOS compile check on main (its `ci.yml` builds the web app only), so `autoRemedy` is off for it:  a catch-up needs a green compile check.  Add an iOS compile job, name it in the registry, and turn `autoRemedy` on.
- CodeCaps for Mac is retired from TestFlight and the Mac App Store (CC-169, owner
  2026-10-19), so the registry carries a `skip` reason rather than a ship workflow:
  the Mac app ships through GitHub release DMGs.  It reports as `skipped`, not
  `BEHIND`, so there is nothing to catch up.
- The live `ship-testflight.sh` sets `DEFAULT_MIN_INTERVAL_SEC=3600` (1 hour, owner
  2026-08-14) while the ios-fleet README documents 2.5 hours.  The check uses 2.5 hours, the
  stricter of the two.  Which one is the standing limit is the owner's call.
