# Fleet App Store Rules, Registry, And Icon Audit

Owner request, 2026-10-02: *"so many apps have outdated icons or no icon at all.  Please
find a way to fix the icon thing since it drives me crazy and never seems to get better.
Let's add to the Google Sheet file about App Store information and TestFlight bundles and
stuff, and make sure that top or end of spreadsheet has a rules/standards/policies sort of
section."*

Everything here is generated.  Nothing in the sheet is hand-maintained, because a
hand-maintained sheet is exactly why it never converged.

## Files

| File | What it does |
|---|---|
| `sheet-rules.json` | The fleet's App Store / TestFlight rules as data.  **This is the file to edit** when a rule changes. |
| `../fleet-apps-sheet-sync.mjs` | Regenerates the registry tabs:  `RULES & STANDARDS`, `App Store Registry`, `TestFlight Builds`, `Icon Audit`, `Fleet Apps` and `Seats and Bots`.  Clears each tab before writing it.  `--dry-run` writes nothing; `--no-asc` skips the two App Store Connect tabs. |
| `../fleet-apps-sheet-facts.json` | Curated facts no registry file carries (successor ASC records, seat platforms, hosted seats).  Edit it, then re-run the sync. |
| `../sheet-read.mjs` | Read-only dump of the sheet, for verifying a sync. |
| `fleet-icon-audit.mjs` | The standing icon check.  Exits non-zero on errors. |
| `fleet_icon_fix_alpha.py` | Stages an opaque version of any iOS 1024 icon that is genuinely transparent. |
| `icon-lock.json` | Approved icon hash per app.  Change an icon on purpose, then re-run `--approve`. |
| `build_number_audit.mjs` | Read-only fleet build-number audit (AFC-675):  every ASC record in `testflight-apps.json`, report-only, `--strict` for CI.  See `docs/ios-testflight-freshness.md`. |
| `ios_testflight_freshness.mjs` | The TestFlight freshness deploy check:  is each app's newest processed build behind its native tree on main?  `--ship-behind` dispatches the app's own ship workflow under the fleet guards;  `--alert` posts to Zulip.  Runs every two hours as the LaunchAgent `com.jay.ios-testflight-freshness`.  See `docs/ios-testflight-freshness.md`. |
| `testflight-apps.json` | The freshness check's registry (appleId, repo, native paths, ship workflow, compile check).  Edit it when an app or its pipeline changes. |
| `install-testflight-freshness.sh` | Installs the check and registry into `~/apps/ios-fleet` and loads the LaunchAgent. |
| `publish-ios-versions.sh` | The canonical fleet iOS version manifest publisher (AFC-540).  **This file is the source of truth and every repo that ships vendors a byte-identical copy.**  It updates `site/ios-versions.json` by opening a BRANCH and a PULL REQUEST against this repository — never a direct write to `main`, which the ruleset refuses — and it never uses the workflow's own read-only `GITHUB_TOKEN`. |
| `publish-ios-versions.test.mjs` | The publisher's contract test.  Run with `node --test`; CI runs it in the "Fleet iOS version manifest publisher tests" step. |

## The Google Sheet

`https://docs.google.com/spreadsheets/d/1fyp76U-GnlRbm5GeevnPY5WxPekxualMiZW5M-5VlSY/edit`

Strictly private.  Service account `fleet-sheets-sync@jay-wedgeworth.iam.gserviceaccount.com`,
key in Infisical Fleet-OPS `/google-sheets-sa` (`GOOGLE_SHEETS_SA`, read through the consumer's own scoped service token).  Never make it public and never query it anonymously.

Runs from an AI-Fleet-Coordinator lane at origin/main (never from a stale copy; an old copy
rolled the sheet back before):

```bash
~/apps/lane new AFC <slug>        # then, inside the lane:
node scripts/fleet-apps-sheet-sync.mjs --dry-run   # live vs new row counts, writes nothing
node scripts/fleet-apps-sheet-sync.mjs             # backs up the workbook, then rewrites the tabs
```

Then run the ops half from a Fleet-OPS lane:  `node scripts/fleet-sheet/fleet-ops-sheet-sync.mjs`.

`publish-ios-versions.sh` (this canonical script, and every byte-identical copy) calls
`~/apps/fleet-apps-sheet-sync.mjs` after a successful manifest publish (override with
`FLEET_SHEET_SYNC`; a host without the shim skips it, a failing shim fails the run).  That file is a guarded
shim:  it runs `~/Code/AI-Fleet-Coordinator/scripts/fleet-apps-sheet-sync.mjs` only when that
tree is clean and at origin/main, and otherwise exits non-zero with the lane command.

## The version manifest publisher (AFC-540)

`site/ios-versions.json` is what every fleet iOS app's in-app update prompt reads, from
`https://raw.githubusercontent.com/Simple-With-Us/AI-Fleet-Coordinator/main/site/ios-versions.json`.
The default URL is compiled into `scripts/ios-fleet/AppUpdatePrompt.swift`.

The publisher in this directory is the CANONICAL copy, and it publishes as a branch plus a
pull request rather than a direct write to `main`.  The reason is the ruleset:  this
repository's ruleset requires `test` and `gitleaks` on `main`, and a ruleset with required
status checks refuses a direct write to the protected branch, so a Contents API PUT to the
default branch is rejected.  The old publisher treated that rejection as non-fatal and the
ship discarded its output, so the only trace anywhere was one warning line and the manifest
sat stale for a week.  A pull request merge is exempt from that gate, so the manifest is
published as a reviewable pull request instead, and the ship logs its URL.

**One implementation, many copies.**  The script is vendored into every repo that ships
(Socratic-Trade, BotFleet, and the Mac runtime copy), and every copy must be byte-identical
to the one here.  A copy that drifts is a copy that can silently go back to writing `main`.

Two rules the copy must keep:

1. **Seed from the live remote, never from the vendored snapshot.**  The `ios-app-versions.json`
   checked into a shipping repo is a stale snapshot; publishing from it would drop fleet apps
   and roll other apps' versions backwards.
   There is no local-snapshot fallback: if the live manifest cannot be read, pass `--base-json`
   or the run fails.
2. **Never publish a document that drops an app the live remote has.**  The live manifest is
   re-read on every pass of the publish loop.  Same class as DealDex #173.
3. **One shared branch, serialized by compare-and-swap, never by force.**  Every publish lands
   on `ios-versions-publish/fleet` and its one open pull request, so two ships cannot open two
   pull requests that conflict on the top-level `updatedAt`.  Each attempt compares commit
   SHAs and uses those same SHAs to read the manifests.  The content write carries the file's
   blob SHA, and branch merges and fast-forwards use non-force ref updates.  A lost race
   causes a fresh read.  If both sides update a row within the same marketing version and
   all other metadata match, the higher decimal build wins.  A late publish preserves the
   newer row on either branch.  Other overlapping row changes require manual reconciliation.
4. **The credential is `GH_TOKEN` (the fleet GH_PAT, passed by the ship workflow) or a scoped Infisical
   read of `GITHUB_PAT` made with this consumer's own scoped service token, read from the consumer's own
   store.**  A bare `gh` login is never used, and a hand-set environment value never replaces the reviewed
   grant.  A failure to arm auto-merge exits non-zero.

## Why the rules block is generated

The old sync wrote a fixed `A1:N` range, so *any* hand-typed row was destroyed on the next
run.  That is precisely why the sheet could never hold a stable standards section.  The
rules block is now rendered from `sheet-rules.json`, so it is impossible to clobber.

The old tab also had four hand-added rows (rows 18-21) written against a completely
different column layout.  They were kept as `Legacy pre-2026-10-02` for a while; that tab
no longer exists.

## Why the repo, and not App Store Connect, is the icon source of truth

Verified against the ASC API on 2026-10-02: `appInfos` exposes only `ageRatingDeclaration`,
`appInfoLocalizations`, and category relationships.  There is **no app-icon resource** — you
cannot even read the icon back.  And for a TestFlight build, the icon the tester sees is
baked into the uploaded **binary**, not read from App Store Connect.  So the repo's asset
catalog is the only place the icon can be checked, and it is the only place a fix lands.

## Severity is measured, not guessed

An early version of the audit read the PNG colour-type byte and reported "alpha channel" as
an App Store rejection.  That produced a **false positive**: Autorotate's iOS 1024 is
colour-type 6 (RGBA) but every pixel is opaque.  A guard that fires on a healthy file is
worse than no guard, because people learn to ignore it.

The audit now measures actual transparency with Pillow:

- `ICON_TRANSPARENT` (error) — a real share of pixels is see-through.  Apple rejects this as
  ITMS-90717 and the app ships with no valid icon.  **CodeCaps and Hog Hunter, 4.8%.**
- `ICON_ALPHA_CHANNEL` (warn) — alpha channel present but 100% opaque.  Harmless today;
  strip it so no validator flags it.  **Autorotate.**
- macOS icon sets are never flagged.  macOS icons are *required* to carry alpha (rounded
  rect, vibrancy); flattening them would break the Mac app.

## Release gate

`publish-ios-versions.sh` runs the audit before publishing and blocks on an error:

```
FLEET_ICON_AUDIT=block   # default: refuse to publish an app with a transparent icon
FLEET_ICON_AUDIT=warn    # report and ship anyway
FLEET_ICON_AUDIT=off     # skip the check
```

## Drift detection

`icon-lock.json` records the approved hash per app.  Any later change shows as `DRIFT` in
the Icon Audit tab until somebody deliberately re-approves.  That is what stops the slow
rot: a rebrand that changes the icon can no longer land silently.

The audit also compares lane worktrees under `~/apps` (`~/apps/lanes/<Repo>/<seat>-<slug>`, and the older
locations until the migration moves them) against the canonical tree, which is how the unlanded Hog Hunter
icon branches were found.  It asks `git worktree list` for them, so it does not depend on folder names.

## Scan hygiene

Vendor checkouts live inside repo working trees — for example
`ContactLogo/build/derivedData/SourcePackages/checkouts/sentry-cocoa/Samples/`.  A naive
recursive glob surfaces a dozen phantom `AppIcon` sets from Sentry's sample apps, and agent
worktrees under `.claude/worktrees/` duplicate the canonical tree.  Both are pruned.

## Re-approving after an intentional icon change

```bash
python3 fleet_icon_fix_alpha.py --app <key>          # stage the fix, inspect it
# copy the staged file over the source in your worktree, commit
node fleet-icon-audit.mjs --approve                  # accept the new icon; land icon-lock.json by PR
node ../fleet-apps-sheet-sync.mjs                    # refresh the sheet, from an AFC lane at origin/main
```

## Vendored TestFlight ship script (AFC-1057)

The shared files below are byte-identical copies from `Simple-With-Us/ContactLogo`.  The base revision is `5f6c81115c110b6739e14a3fd45c85a068c25c8b`.  The staging and ship scripts come from [ContactLogo #381](https://github.com/Simple-With-Us/ContactLogo/pull/381) at `a2ef92697450a9b73a8feea6b53da15a546de53a`.  The iOS preparation and import scripts come from [ContactLogo #385](https://github.com/Simple-With-Us/ContactLogo/pull/385) at `40154a84c51bde182092b4dbb825f6c0ee98c9a9`.  The ASC client and its transport and hardening tests are pinned to [ContactLogo #386](https://github.com/Simple-With-Us/ContactLogo/pull/386) at `be7ec1aaef18c049595ee9034fd222c1e128d795`.  Verify the checksums before promotion.

| File | sha256 |
|---|---|
| `ship-testflight.sh` | `23c72cdc3939e6c08f05cb03542c94cb32e84d1b43aacf4ec44b6a4840a44b09` |
| `asc-api.mjs` | `b9ea0d7168ac1cb8450f17d7a2112199801f74f7c98bb8b87411e2a4795cb0fe` |
| `asc-key.mjs` | `95435f6a814d51fd002c679f55a5d0239478f2c6c2eed35a35f62f975d17c4d0` |
| `shared-build.mjs` | `b05a55bcc572301129bd3b330d7c0d68f108a2fcc15f61c66a072aad2413d633` |
| `version-plan.mjs` | `c2f45059b2462a1c6d0c204999cb6da3c50ea2d74b5d829254b143a252dff221` |
| `ExportOptions-appstore.plist` | `9aa720f20672f52cd4f8450d836a0efb5aadf706ecce36a79cc7d03842fa6337` |
| `ExportOptions-export-ipa.plist` | `6399bf571f45b61018a822c8ed21ec84bfda56d699c3d3ab4560c82fde8b1ff1` |
| `ios-stage-asc-key.sh` | `840bb0e8d2a3271208a401b5c79ce632a5862b700ba4d14cd445daa3742053d9` |
| `ios-appstore-gm-prepare.sh` | `31a9a1fe2372c1005b52b7d4c1059580127f9e6201231bb471a8a7d6b817a868` |
| `ios-import-distribution.sh` | `76ac2909eed575dbbb301147d9a4757693e476f28e3a73f9c563b7678c22ad9f` |

The last three come from the reference repository's `scripts/`, not its `scripts/ios-fleet/`.  `apps.json`
is the reference file plus the `muster` row, and `publish-ios-versions.sh` stays this
repository's canonical publisher, which the ship script calls after a successful upload.

Dispatch `.github/workflows/muster-ios-ship.yml` from main with the reviewed full commit in `release_sha`.  The default run verifies a signed IPA for the app and widget.  To upload the same revision, set `export_only` to false.  The iOS app uses the system CryptoKit HPKE suite and includes its export answer in the device property list.  The shared client only reads the compliance record.  Reassess [Apple’s documentation requirements](https://developer.apple.com/help/app-store-connect/reference/app-information/export-compliance-documentation-for-encryption/) before adding any other encryption implementation.  The separate notes step looks up the exact build and verifies What to Test.

Use `.github/workflows/muster-ios-external.yml` on main to check the exact upload.  The default `status` mode only reads.  The `submit` mode requests Beta App Review for a private external group.  With no groups yet, explicitly permit the empty internal prerequisite.  This workflow sends no invitations and never enables a public link.

`load-ship-secrets.mjs` and `load-ship-secrets.test.mjs` are this repository's own, not vendored.  The ship workflow reads the App Store Connect key and the Apple Distribution certificate from Infisical through the repository's existing scoped readers (`INFISICAL_ASC_READ_TOKEN`, `INFISICAL_MAC_CERTS_READ_TOKEN`, `INFISICAL_FLEET_OPS_PROJECT_ID`) and keeps no credential as a repository secret.  A missing token, project id or value fails the run before Xcode.
