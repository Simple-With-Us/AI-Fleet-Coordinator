import Foundation

/// The labeled sample host, available in every configuration.  A Release build still
/// starts disconnected and reaches this only through the Settings sample preview, so
/// the sample can never claim to be a paired host.
extension CompanionSnapshot {
    /// A labeled sample.  It never claims to be the live Mac or the live server.
    public static var fixture: CompanionSnapshot { CompanionSnapshot(
        connection: .fixture,
        banner: "Fixture host.\u{00A0} Not the live fleet.\u{00A0} Nothing here reads or changes the Mac or the server.",
        mac: PlaceCard(state: .attention, line: "Service and agent need attention", source: "Fixture host"),
        server: PlaceCard(state: .attention, line: "Reporting stopped", source: "Reported by the server"),
        verdict: "Needs Attention",
        refreshedNote: "Fixture report, not a live reading",
        operatorPaused: false,
        inFlightTitle: nil,
        services: [
            row("svc-core", "Sample Core Service", "Running, keep-running", .healthy, "On The Mac", [
                offer("service/svc-core/start", "Start Sample Core Service", "On The Mac", "Starts the sample only."),
                offer("service/svc-core/stop", "Stop Sample Core Service", "On The Mac", "Stops the sample only."),
                offer("service/svc-core/restart", "Restart Sample Core Service", "On The Mac", "Restarts the sample only."),
            ]),
            row("svc-bridge", "Sample Platform Bridge", "Exited", .attention, "On The Mac", [
                offer("service/svc-bridge/restart", "Restart Sample Platform Bridge", "On The Mac", "Restarts the sample only."),
            ]),
        ],
        agents: [
            row("agent-launch", "Sample LaunchAgent", "Running", .healthy, "On The Mac", [
                offer("agent/agent-launch/stop", "Stop Sample LaunchAgent", "On The Mac", "Stops the sample only."),
                offer("agent/agent-launch/restart", "Restart Sample LaunchAgent", "On The Mac", "Restarts the sample only."),
            ]),
            row("hog-hunter", "Sample Hog Hunter", "Read-only on the phone", .attention, "On The Mac", [
                offer("agent/hog-hunter/stop", "Stop Hog Hunter", "On The Mac", "Not available on the phone."),
            ]),
        ],
        grid: [
            row("grid-open", "Sample Seat", "Subagent configuration changed", .attention, "On The Mac", [
                offer("grid/grid-open/fix", "Send Fix To Mac", "On The Mac", "Stays on the Mac."),
            ]),
            row("grid-red", "Sample Server Seat", "One red cell", .attention, "On The Mac", []),
        ],
        drift: [
            row("drift-1", "Subagent Rule Changed", "Previously passed • now drifted", .attention, "On The Mac", [
                offer("history/clear", "Clear History", "On The Mac", "Stays on the Mac."),
            ]),
        ],
        seatSetup: [
            row("setup-mac", "Sample Seat On The Mac", "Engine files present", .healthy, "On The Mac", []),
            row("setup-server", "Sample Server Seat", "Sample inventory from the server", .healthy, "Reported by the server", []),
        ],
        units: [
            row("unit-status", "Server Status Timer", "Last report is overdue", .attention, "Reported by the server", [
                offer("unit/unit-status/restart", "Restart Reporting Timer", "On The Server", "Restarts the sample timer.  Check for a new report afterward."),
                offer("unit/unit-status/logs", "Read Logs", "On The Server", "Shown once, then discarded."),
            ]),
            row("unit-app", "Sample App Unit", "failed", .attention, "Reported by the server", [
                offer("unit/unit-app/start", "Start Sample App Unit", "On The Server", "Changes the sample only."),
                offer("unit/unit-app/stop", "Stop Sample App Unit", "On The Server", "Needs a second tap.\u{00A0} Changes the sample only."),
                offer("redeploy/unit-app", "Redeploy Sample App", "On The Server", "Needs a second tap.\u{00A0} No application is redeployed."),
            ]),
        ],
        operatorRows: [
            row("op-router", "Wake Router", "OK in the sample", .healthy, "Reported by the Operator", []),
            row("op-letters", "Letter Registry", "2 live chats in the sample", .healthy, "Reported by the Operator", []),
            row("op-pause", "Pause", "Not paused", .healthy, "Reported by the Operator", [
                offer("listener/pause-wakes", "Pause Wakes", "On The Server", "Pauses sample wake delivery.  Other Operator work continues."),
                offer("listener/resume", "Resume", "On The Server", "Resumes all paused sample Operator work."),
                offer("test-wake/sample", "Test Wake", "On The Server", "Stays on the Mac."),
                offer("settings/operator", "Edit Operator Settings", "On The Server", "Stays on the Mac."),
            ]),
        ],
        resources: [
            row("resource-cpu-weight", "CPU Weight", "Fixture value 100", .healthy, "Reported by the server", [
                offer("resource/cpu-weight", "Set CPU Weight", "On The Server", "Changes the relative share for two sample workers."),
            ]),
            row("resource-ram", "Pressure RAM Limit", "8 GiB", .healthy, "Reported by the server", []),
        ],
        updates: [
            row("update-cli", "Fleet CLI Update", "Idle in the sample", .healthy, "Reported by the server", [
                offer("update/update-cli", "Run Update", "On The Server", "Updates the sample only.\u{00A0} Nothing is upgraded."),
            ]),
        ],
        apps: [
            row("app-diagnostics", "Sample Diagnostics", "1 sample lane, no live pull request", .healthy, "From the paired host", [
                offer("refresh-fleet-view", "Refresh Apps And Work", "On The Mac", "Refreshes the sample only."),
            ]),
        ],
        seats: [
            row("seat-1", "Sample Seat", "Letter EE, platform Sample Platform, alive", .healthy, "From the paired host", [
                offer("refresh-seats", "Refresh Seats", "On The Mac", "Refreshes the sample only."),
            ]),
            row("seat-2", "Sample Server Seat", "No session title leaves the machine", .unavailable, "Reported by the server", []),
        ],
        knobs: [
            row("knob-theme", "Diagnostics Interval", "Every 15 minutes", .healthy, "From the paired host", [
                offer("knob/theme/set", "Change Interval", "Across The Fleet", "Knob writes stay off the phone."),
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
            row("vm-1", "Sample Virtual Machine", "Two desktops share this group", .healthy, "Reported by the server", []),
            row("vm-mac", "Mac Development VM", "Idle", .healthy, "On The Mac", []),
        ],
        bearers: [
            row("bearer-1", "Sample Seat Credential", "Active • expires in 14 days", .healthy, "From the paired host", [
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
    ) }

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
    var item = ReadingRow(id: id, title: title, detail: detail, state: state, source: source, controls: controls)
    item.observation = ObservationStamp(
        collectedAt: Date().addingTimeInterval(id == "unit-status" ? -53 * 60 : -3 * 60),
        validFor: 45 * 60, generation: id == "unit-status" ? "204" : "205"
    )
    func fields(_ entries: (String, String)...) { item.evidence = entries.map { EvidenceField($0.0, $0.1) } }
    switch id {
    case "svc-core":
        fields(("Manager", "pm2"), ("Policy", "Keep running"), ("Active work", "None reported"))
        item.related = [ReadingKey(.appProcesses, "proc-mac")]
    case "svc-bridge":
        fields(("Manager", "launchd"), ("Last exit", "Status 1"), ("Active work", "None reported"))
    case "agent-launch": fields(("Installed", "Yes"), ("Previous exit", "Status 0"), ("Scope", "Login session"))
    case "hog-hunter": fields(("Current state", "Idle"), ("Previous exit", "Status 2"), ("Managed on", "Mac"))
    case "grid-open", "drift-1", "seat-1", "setup-mac":
        item.seatID = "seat-1"
        if id == "drift-1" || id == "grid-open" { item.ruleID = "sample-subagents" }
        fields(("Host", "Mac"), ("Platform", "Sample Platform"), ("Sessions", "1 live"), ("Quota", "Not reported"))
    case "grid-red", "seat-2", "setup-server":
        item.seatID = "seat-2"
        if id == "grid-red" { item.ruleID = "sample-instructions" }
        fields(("Host", "Server"), ("Inventory", "Installed"), ("Sessions", "Unknown"), ("Quota", "Not reported"))
    case "unit-status":
        item.recovery = .reporterStopped
        fields(("Unit", "sample-reporting.timer"), ("Scope", "User"), ("Report deadline", "45 minutes"),
               ("Affected readings", "Host metrics, disks and processes"))
        item.related = [ReadingKey(.serverStatus, "unit-app")]
    case "unit-app":
        fields(("Scope", "System"), ("Last exit", "Status 1"), ("Active work", "None reported"))
        item.related = [ReadingKey(.appProcesses, "proc-server")]
    case "op-pause": fields(("Scope", "All wake deliveries"), ("Unaffected", "Inbox and Notes processing"))
    case "op-router":
        fields(("Session", "Sample EE • Mac"), ("Route", "Selected"), ("Delivery", "Awaiting acknowledgement"),
               ("Notes queue", "Enabled • 0 held"))
        item.related = [ReadingKey(.operator, "op-letters"), ReadingKey(.operator, "op-pause")]
    case "op-letters": fields(("Active", "EE • Mac, FF • Server"), ("Held wakes", "0"))
    case "resource-cpu-weight": fields(("Range", "1–10,000"), ("Unit", "Relative weight"), ("Applies to", "2 worker jobs"))
    case "resource-ram": fields(("Consumption", "5.2 GiB"), ("Applies to", "Worker group"))
    case "update-cli": fields(("Installed", "1.5"), ("Available", "1.6"), ("Scope", "Server CLI"))
    case "app-diagnostics":
        fields(("Repository", "Fixture-App"), ("Host", "Mac"), ("Seat", "Sample Seat"),
               ("Branch", "sample/diagnostics"), ("Claim", "Sample work"), ("Pull request", "None"))
        item.related = [ReadingKey(.seats, "seat-1")]
    case "knob-theme": fields(("Origin", "Override"), ("Default", "30 minutes"), ("Consumer", "Diagnostics worker"))
    case "tool-doctor": fields(("Version", "1.5"), ("Tests", "9 passed • 1 unavailable"))
    case "tool-worker": fields(("Last heartbeat", "Missed"), ("Reachability", "No response"))
    case "proc-mac":
        fields(("Executable", "sample-core"), ("PID", "142"), ("Started", "9:04 AM"), ("Port", "8421"))
        item.related = [ReadingKey(.services, "svc-core")]
    case "proc-server":
        fields(("Executable", "sample-worker"), ("PID", "901"), ("Started", "10:18 AM"), ("Port", "None"))
        item.related = [ReadingKey(.serverStatus, "unit-app")]
    case "vm-1": fields(("Host", "Server"), ("Group", "Shared desktops A and B"), ("Control", "BotFleet"))
    case "vm-mac": fields(("Host", "Mac"), ("Desktop", "Local development"), ("Control", "BotFleet"))
    case "bearer-1": fields(("Seat", "Sample Seat"), ("Conflicts", "None reported"), ("Delivery", "Acknowledged"))
    default: break
    }
    return item
}

private func offer(_ id: String, _ title: String, _ place: String, _ risk: String) -> ControlOffer {
    ControlPolicy.offer(id: id, title: title, place: place, risk: risk)
}
