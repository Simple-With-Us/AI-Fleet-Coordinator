# Muster Mac Workflow Audit

AFC-941 covers navigation, action availability, report freshness, accessibility, and recovery in the native Mac app.

| Area | Improvement |
| --- | --- |
| Overview, Sidebar, And Quick Open | Put common destinations first, preserve known findings when a source is unavailable, and give search results native keyboard and accessibility behavior. |
| Startup And Service Recovery | Place the app’s login preference in Settings → General → Startup, show pending macOS approval, and keep service recovery with its own settings. |
| Background Agents And Services | Require current, installed and authorized state for controls.  Match a running PID and its start time before offering Stop or Restart.  The helper rechecks the launchd label before restarting.  A stopped agent can start.  A loaded idle agent can run now or be unloaded.  Keep older exits visible as history. |
| Server Status And Resource Limits | Match unit controls to the current report and the Mac’s permissions for that scope.  When the permissions cannot be read, point to Fleet Checkout in Settings.  Journal plans must match the unit and configured alias before approval and again before dispatch.  Draft edits survive a refresh. |
| Server Updates And Action History | Recheck a submitted update after closing its result sheet.  Show an expired receipt under Problems in Action History.  Search the recent action log before limiting displayed rows, with a separate filter for start and submission events. |
| Seats, Apps & Work, And Operator | Use current findings consistently across rows and counts, expand matching results, and give repeated actions a clear spoken target. |
| Bearers | Keep identities visible when status is unavailable or conflicting.  A fresh poll clears the post-action wait.  Controls require one current row with known status. |
| Tools, Processes, And Worker Health | Keep saved report freshness visible, distinguish a check that could not run from a failed request, and show a useful reason when a control is unavailable. |

The LaunchAgent collector requires an explicit missing-service response before it reports a label as unloaded.  Failures to read the label stay unverified.  The tools collector uses the supported minisign version flag.

## Verification

The native build and tests ran with the macOS 27.2 SDK.  From the repository root:

```sh
/usr/bin/python3 scripts/test_fleet_mac_services.py
python3 scripts/test_fleet_tools_doctor.py
python3 scripts/test_fleet_ops_control.py
```

The LaunchAgent collector passed 27 tests.  Fleet Doctor passed 181 tests.  Fleet Ops Control passed 380 tests.

From `muster/`:

```sh
xcodebuild -project Muster.xcodeproj -scheme Muster -configuration Debug \
  -sdk macosx -destination 'platform=macOS' -derivedDataPath .build/Panels \
  CODE_SIGNING_ALLOWED=NO build-for-testing
MUSTER_DRIFT_LIVE=1 xcrun xctest .build/Panels/Build/Products/Debug/MusterTests.xctest
MUSTER_PANEL_SNAPSHOT_DIR="$PWD/.build/private-audit/four-findings-panels" \
  xcrun xctest .build/Panels/Build/Products/Debug/MusterPanelTests.xctest
```

The build succeeded.  The full native suite passed 2,087 tests, including a live drift watcher against a temporary fixture.  All nine panel tests passed and rendered 88 snapshots across window sizes and appearances.  Bitrig’s preview command exited with status 69 in the terminal session.

The signed distribution path and build identity are described in [Muster Auto-Update](AUTO-UPDATE.md).

## Control Availability Follow-Up

| Finding | Change |
| --- | --- |
| A current Background Agents report can show a blank Actions column when Muster cannot read the local allowlist. | Explain the missing allowlist once and point to Fleet Checkout.  When an installed agent has no verified running process, explain the refresh step in its row. |
| The BotFleet Server login switch can be disabled without a reason beside it. | Show whether a service check or another action is in progress, a fresh read is needed, or the installed service lacks startup policy support. |
| A fresh install follows macOS appearance even though the current default is Light. | Use one Light fallback for the main window, Settings, and Dock icon.  Keep explicit Light, Dark, and System choices. |

The offscreen sidebar snapshots omit native vibrancy.  Foreground sidebar contrast needs a foreground window for verification.

Muster’s install transaction suite verifies the Operator Settings fixture against the complete sources that produce it.  After editing a producer, run `python3 muster/script/make_operator_settings_fixture.py --write` from the repository root, then run `python3 -m unittest discover -s muster/script -t muster/script -v`.  This refresh changed one producer fingerprint and preserved the 15 synthetic receipts.  The suite ran 111 tests successfully with one skipped on this Mac.
