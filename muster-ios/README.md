# Muster for iPhone and iPad

Muster shares the Mac’s 18 destination identifiers and titles.  The workflow inventory in `docs/muster-ios/workflows.json` describes the target behavior, inputs, host, permission and evidence for each task.  The Swift tests read the actual Mac sidebar source and fail on missing, reordered or renamed panels.

## Try the Companion

Debug starts on a clearly labeled sample host.  A fresh Release install starts disconnected.  Release can receive encrypted health and seat readings after explicit enrollment on a device with a Secure Enclave.  The default simulator targets use CI identifiers.

On the Release welcome screen, choose **Explore Sample Data** to try all 18 panels.  Choose **End Sample Preview** to return to the disconnected view.  **Get Started** reopens the welcome screen.  **Check a Pairing Code** accepts a pasted code or asks for camera access when you choose to scan.  Compare the full owner fingerprint and hub address with your Mac.  Checking a code runs locally.  Choosing **Fingerprints Match — Request Read-Only Pairing** registers the device's four public keys.  Compare the full device fingerprint on both screens before approving on the Mac.

An enrolled phone or iPad checks the owner-signed trust list before reading its own mailbox.  It checks on returning to the app and every minute while active.  Pull to refresh checks the mailbox immediately within the app’s read budget.  Backgrounded and locked devices catch up on their next active session.  **Settings → Disconnect** removes local enrollment and cached readings.  Removing the device on the Mac withdraws it from the signed trust list.

- **Overview** opens the exact affected record.  Mark an observation reviewed without clearing the condition.  Pin any panel to return to it quickly.  An independent new reading or a changed status brings the alert back.  During a scroll, the alert order holds until you stop.  Opening a row always resolves the latest reading.  When the queue is quiet, the latest reported action links to Activity.
- **Fleet** groups the panels by Mac, server and fleet.  Follow a process to its owner or a drift entry to its rule.  Check CPU weight, enter a value from 1 to 10,000 and inspect the old value, proposed value and affected jobs before approving.
- **Activity** retains the request ID, reviewed plan reference, outcome and follow-up observation.  Search history by name, host, ID or state.  Logs disappear on dismissal or loss of focus.  An unreadable or externally changed receipt file locks controls.  The original request must be saved before a change can begin.  A refusal stays in Activity and a failed final save leaves the original request unresolved.
- **Search** accepts panel names, familiar verbs, evidence and receipts.  A match opens a destination.  It cannot run an operation.
- On a wide iPad, use the sidebar, list and detail together.  Command-1 through Command-3 open Overview, Fleet and Activity.  Command-K opens Search.  Narrow windows use a stack per tab.  Dynamic Type and VoiceOver have text alternatives to the visual status cues.

## Acceptance Walkthroughs

1. Open **Server Status Timer** from Overview.  The report is 53 minutes old and a separate sample probe says the user timer stopped.  Review its scope and restart.  Simulate approval in Debug.  On **Outcome Unknown**, leave and reopen Muster.  **Check Status** retrieves the same sample request.  **Check Unit** separately establishes the next report generation.  The other failed unit must remain visible.
2. Open **Seats**, then **Compare Seats**.  Review differences, switch to all checks and inspect a rule.  Rotate or resize while filtered.  Review the next drift without losing the selection.  The sample does not share seat data.  A permitted manual handoff contains the seat ID and rule ID only.
3. Submit an update, leave the app, and recover the same request in Activity.  Check Status uses the completion time saved with the original sample result.  An older submission with no matching result stays unresolved.  A submitted request must never appear as an observed successful update.  Disconnecting clears the report session and keeps the receipt archive.  Disconnecting does not revoke a trusted device.

The archive retains the latest 100 resolved sample actions marked for recent history.  It also keeps unmarked legacy records, host receipts, pending requests, reporter follow-ups and the most recent reporter proof.  Activity shows one entry per matching receipt and separates reported actions from drift.

## Integration Boundaries

The phone accepts an in-memory stream of authenticated projections through `CompanionStore.startReportSession` and `receiveVerifiedReport`.  The caller must authenticate the device, verify and decrypt each envelope and enforce durable replay protection before admission.  The adapter rejects late sessions and regressing collection times, preserves each reading’s origin, and never enables actions.  No caller to the live bridge is installed here.

The opt-in Hub delivery API and executor ledger have a separate implementation under AFC-1025.  Production callers must persist the original sealed request before sending, verify the approval at execution, and verify an exact signed result before settling a receipt.  The fixture plan comparison and simulated approval have no authority over a host.  One-time bearer values, policy changes, group power, login items, direct BotFleet operations, compliance fixes, Test Wake and operator settings remain local to the owning application.

Seat Setup and Seats can compare the inventory supplied by a verified server report.  The app matches the platform, item and holder before comparing installation and version.  Unknown, absent and stale reports stay distinct.  The six Mac compliance categories require separate Mac evidence.  An inventory result never marks a check as passed or authorizes a repair.

The widget shows the status and collection time of an accepted server report for the same 45-minute window as Server Status.  The sample pending count expires after 15 minutes.  Refreshing the app cannot extend that window.  The summary excludes names, paths, action results and IDs.  The App Group summary is readable after the first unlock.  WidgetKit applies the user’s privacy settings to the status and time.  Full protection remains on the receipt archive.  Debug and Release use separate protected files in the App Group.  Release cannot decode the Debug pending count.  A disconnect clears the local summary and requests a timeline reload.  Live Activity progress remains a Debug sample.  Signed reports, paired transport, production entitlements, live approval keys, device revocation and trust-list recovery are separate acceptance requirements.  No account or signing changes are made by this target.

## App Icon And Colors

The icon, the accent color and the launch background live in `App/Assets.xcassets`.  `python3 script/generate_app_icons.py` regenerates the three 1024 pixel icons (light, dark and tinted) from the owner's artwork in `muster/icon-source/`.  `python3 -m unittest discover -s script -t script` checks the icon files, the color sets and the project settings that name them.  The accent is the brand teal in every appearance, with a darker and a lighter variant for Increase Contrast.

## Build

The workflow is `.github/workflows/muster-ios.yml`.  Locally, with Xcode and XcodeGen:

```sh
cd muster-ios
swift test
swift test -c release
bash Tests/CompanionStoreHarness/run.sh
xcodegen generate
xcodebuild -project MusterIOS.xcodeproj -scheme MusterIOS \
  -destination 'generic/platform=iOS Simulator' \
  CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO build
```

## Native Journey Tests

After both device families pass, the workflow saves the tested Debug app in the `muster-simulator-app` artifact for seven days.  On a Mac, extract `Muster-Simulator.zip` and drag `MusterIOS.app` onto a compatible running iPhone or iPad simulator.  The app opens with sample data.  This simulator build cannot be installed on a physical device.

The simulator app and widget use the same App Group declaration as the device project.  The ordinary Debug and Release build checks stay unsigned.  The simulator test runner uses a local ad hoc signature and a hosted test writes and reopens a redacted summary at a unique path inside that group.  No development team or device profile is required for these tests.  Rendering a timeline on a locked device remains a hardware check.

Run `bash Tests/run-simulator-journeys.sh` on a Mac with XcodeGen and available iPhone and iPad simulators running iOS 18 or later.  The script creates an isolated project and runs the same XCUITest cases on both devices.  The tests open the timer’s exact plan, check the user scope and stop before authentication.  They compare seats, switch between Differences and All Checks and verify selection after a tab change.  They also check that pins stay isolated across launches and show both host rows at the largest accessibility text size.  Each result bundle retains screenshots of the sample screens.  The fresh test receipt store is available only in Debug on the simulator.  The script fails if either device family is unavailable.

## Device Build

`xcodegen generate --spec project-device.yml` generates `MusterIOSDevice.xcodeproj` with the registered app and widget identifiers and their shared App Group.  The simulator project stays separate.  The device spec supplies no team, signing credentials or provisioning profile.  Inspect the settings before a provisioned build with `xcodebuild -project MusterIOSDevice.xcodeproj -scheme MusterIOS -configuration Release -destination 'generic/platform=iOS' -showBuildSettings`.  Verify the app and widget signatures, access to the shared container and isolation between Debug and Release on hardware.

A provisioned device build needs the registered app identifier `com.simplewithus.muster.ios`, the registered widget identifier `com.simplewithus.muster.ios.widgets`, the `group.com.simplewithus.muster` App Group in `Device/Muster.entitlements`, a development team and a provisioning profile for each identifier.  Still gated: the notification service extension identifier `com.simplewithus.muster.ios.notifications` is not registered in the Developer portal, so `project-device.yml` carries its device settings while the app target stays free of it.  Once that identifier exists, add `- target: MusterNotifications` with `embed: true` to the app target's dependencies, and give the extension a keychain access group that reaches the shared notification key and an `aps-environment` entitlement.  Neither entitlement is in this repository.  Nothing here registers an identifier, signs, uploads or changes App Store Connect.
