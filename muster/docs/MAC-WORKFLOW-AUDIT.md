# Muster Mac Workflow Audit

AFC-941 covers navigation, action availability, report freshness, accessibility, and recovery in the native Mac app.

| Area | Improvement |
| --- | --- |
| Overview, Sidebar, And Quick Open | Put common destinations first, preserve known findings when a source is unavailable, and give search results native keyboard and accessibility behavior. |
| Startup And Service Recovery | Place the app’s login preference in Settings → General → Startup, show pending macOS approval, and keep service recovery with its own settings. |
| Background Agents And Services | Require current, installed and authorized state for controls.  A running agent can stop or restart.  A stopped agent can start.  A loaded idle agent can run now or be unloaded.  Keep older exits visible as history. |
| Server Status And Resource Limits | Match unit controls to the report, scope and permissions.  Review verifies the selected scope and uses the current receipt.  Draft edits survive a refresh. |
| Server Updates And Action History | Recheck a submitted update after closing its result sheet.  Search the recent action log before limiting displayed rows, with a separate filter for start and submission events. |
| Seats, Apps & Work, And Operator | Use current findings consistently across rows and counts, expand matching results, and give repeated actions a clear spoken target. |
| Tools, Processes, And Worker Health | Keep saved report freshness visible, distinguish a check that could not run from a failed request, and show a useful reason when a control is unavailable. |

The LaunchAgent collector requires an explicit missing-service response before it reports a label as unloaded.  Failures to read the label stay unverified.  The tools collector uses the supported minisign version flag.

Native macOS verification used the 27.2 SDK.  The final focused run covered 288 test cases.  Nine native panel tests rendered default and minimum window sizes in light and dark appearances, and 24 LaunchAgent collector tests and 181 Fleet Doctor tests passed.

The signed distribution path and build identity are described in [Muster Auto-Update](AUTO-UPDATE.md).
