import Foundation

#if DEBUG
extension CompanionSnapshot {
    /// A labeled sample.  It never claims to be the live Mac or the live server.
    public static let fixture = CompanionSnapshot(
        connection: .fixture,
        banner: "Fixture host.\u{00A0} Not the live fleet.\u{00A0} Nothing here reads or changes the Mac or the server.",
        mac: PlaceCard(state: .attention, line: "1 drifted agent", source: "Fixture host"),
        server: PlaceCard(state: .attention, line: "1 unit needs attention", source: "Reported by the server"),
        verdict: "Needs Attention",
        refreshedNote: "Fixture report, not a live reading",
        operatorPaused: false,
        inFlightTitle: nil,
        services: [
            row("svc-core", "Sample Core Service", "Running, keep-running", .healthy, "On The Mac", [
                offer("service/svc-core/start", "Start Sample Core Service", "On The Mac", "Starts the fixture row only."),
                offer("service/svc-core/stop", "Stop Sample Core Service", "On The Mac", "Stops the fixture row only."),
                offer("service/svc-core/restart", "Restart Sample Core Service", "On The Mac", "Restarts the fixture row only."),
            ]),
            row("svc-bridge", "Sample Platform Bridge", "Exited", .attention, "On The Mac", [
                offer("service/svc-bridge/restart", "Restart Sample Platform Bridge", "On The Mac", "Restarts the fixture row only."),
            ]),
        ],
        agents: [
            row("agent-launch", "Sample LaunchAgent", "Running", .healthy, "On The Mac", [
                offer("agent/agent-launch/stop", "Stop Sample LaunchAgent", "On The Mac", "Stops the fixture row only."),
                offer("agent/agent-launch/restart", "Restart Sample LaunchAgent", "On The Mac", "Restarts the fixture row only."),
            ]),
            row("hog-hunter", "Sample Hog Hunter", "Read-only on the phone", .attention, "On The Mac", [
                offer("agent/hog-hunter/stop", "Stop Hog Hunter", "On The Mac", "Not available on the phone."),
            ]),
        ],
        grid: [
            row("grid-open", "Sample Seat", "Pass on the Mac engine", .healthy, "On The Mac", [
                offer("grid/grid-open/fix", "Send Fix To Mac", "On The Mac", "Stays on the Mac."),
            ]),
            row("grid-red", "Sample Other Seat", "One red cell", .attention, "On The Mac", []),
        ],
        drift: [
            row("drift-1", "Sample rule turned red", "Fixture history", .attention, "On The Mac", [
                offer("history/clear", "Clear History", "On The Mac", "Stays on the Mac."),
            ]),
        ],
        seatSetup: [
            row("setup-mac", "Sample Seat On The Mac", "Engine files present", .healthy, "On The Mac", []),
            row("setup-server", "Sample Seat On The Server", "Inventory from the fixture spool", .healthy, "Reported by the server", []),
        ],
        units: [
            row("unit-status", "Sample Status Timer", "active", .healthy, "Reported by the server", [
                offer("unit/unit-status/restart", "Restart Sample Status Timer", "On The Server", "Changes the fixture row only."),
                offer("unit/unit-status/logs", "Read Logs", "On The Server", "Shown once, then discarded."),
            ]),
            row("unit-app", "Sample App Unit", "failed", .attention, "Reported by the server", [
                offer("unit/unit-app/start", "Start Sample App Unit", "On The Server", "Changes the fixture row only."),
                offer("unit/unit-app/stop", "Stop Sample App Unit", "On The Server", "Needs a second tap.\u{00A0} Changes the fixture row only."),
                offer("redeploy/unit-app", "Redeploy Sample App", "On The Server", "Needs a second tap.\u{00A0} No application is redeployed."),
            ]),
        ],
        operatorRows: [
            row("op-router", "Wake Router", "OK in the fixture", .healthy, "Reported by the Operator", []),
            row("op-letters", "Letter Registry", "2 live chats in the fixture", .healthy, "Reported by the Operator", []),
            row("op-pause", "Pause", "Not paused", .healthy, "Reported by the Operator", [
                offer("listener/pause-wakes", "Pause Wakes", "On The Server", "Pauses the fixture only."),
                offer("listener/resume", "Resume", "On The Server", "Resumes the fixture only."),
                offer("test-wake/sample", "Test Wake", "On The Server", "Stays on the Mac."),
                offer("settings/operator", "Edit Operator Settings", "On The Server", "Stays on the Mac."),
            ]),
        ],
        resources: [
            row("resource-cpu-weight", "CPU Weight", "Fixture value 100", .healthy, "Reported by the server", [
                offer("resource/cpu-weight", "Set CPU Weight", "On The Server", "Changes the fixture value only."),
            ]),
            row("resource-ram", "Pressure RAM Limit", "Fixture value", .healthy, "Reported by the server", []),
        ],
        updates: [
            row("update-cli", "Fleet CLI Update", "Idle in the fixture", .healthy, "Reported by the server", [
                offer("update/update-cli", "Run Update", "On The Server", "Marks the fixture only.\u{00A0} Nothing is upgraded."),
            ]),
        ],
        apps: [
            row("app-afc", "AI Fleet Coordinator", "1 fixture lane, no live pull request", .healthy, "From the paired host", [
                offer("refresh-fleet-view", "Refresh Apps And Work", "On The Mac", "Refreshes the fixture only."),
            ]),
        ],
        seats: [
            row("seat-1", "Sample Seat", "Letter EE, platform OpenCode, alive", .healthy, "From the paired host", [
                offer("refresh-seats", "Refresh Seats", "On The Mac", "Refreshes the fixture only."),
            ]),
            row("seat-2", "Sample Server Seat", "No session title leaves the machine", .unavailable, "Reported by the server", []),
        ],
        knobs: [
            row("knob-theme", "Sample Knob", "Last known value, age not live", .healthy, "From the paired host", [
                offer("knob/theme/set", "Set Sample Knob", "Across The Fleet", "Knob writes stay off the phone."),
            ]),
        ],
        tools: [
            row("tool-doctor", "Fleet Tools Doctor", "Fixture report", .healthy, "From the paired host", []),
            row("tool-worker", "Worker Health", "Fixture heartbeat", .attention, "Reported by the server", []),
        ],
        processes: [
            row("proc-mac", "Sample Mac Process", "Matched by launchd label", .healthy, "On The Mac", []),
            row("proc-server", "Sample Server Process", "Matched by systemd unit", .healthy, "Reported by the server", []),
        ],
        machines: [
            row("vm-1", "Sample Virtual Machine", "Read-only", .healthy, "Reported by the server", []),
        ],
        bearers: [
            row("bearer-1", "Sample Bearer", "Active, expiry shown, value never shown", .healthy, "From the paired host", [
                offer("bearer/bearer-1/rotate", "Rotate Sample Bearer", "On The Mac", "Stays on the Mac."),
            ]),
        ],
        history: [
            AuditRow(
                id: "audit-seed", title: "Fixture history",
                detail: "No live action has run.", state: .healthy, when: "Earlier"
            ),
        ],
        about: [
            row("about-bridge", "Bridge", "Off.\u{00A0} This build has no live host.", .unavailable, "This phone", []),
            row("about-build", "This Build", "Muster for iPhone and iPad, fixture client", .healthy, "This phone", []),
        ]
    )

    public static let fixtureHostFingerprint = String(repeating: "ab", count: 32)
    public static let fixtureDeviceFingerprint = String(repeating: "cd", count: 32)

    public static func pairingCode(fingerprint: String) -> String {
        "muster-fixture/1/\(fingerprint)"
    }

    public static func acceptPairingCode(_ code: String) -> Bool {
        code == pairingCode(fingerprint: fixtureHostFingerprint)
    }
}

private func row(
    _ id: String, _ title: String, _ detail: String, _ state: ReadingState, _ source: String,
    _ controls: [ControlOffer]
) -> ReadingRow {
    ReadingRow(id: id, title: title, detail: detail, state: state, source: source, controls: controls)
}

private func offer(_ id: String, _ title: String, _ place: String, _ risk: String) -> ControlOffer {
    ControlPolicy.offer(id: id, title: title, place: place, risk: risk)
}
#endif
