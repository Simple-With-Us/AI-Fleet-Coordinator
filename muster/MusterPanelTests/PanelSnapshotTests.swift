import AppKit
import Combine
import SwiftUI
import XCTest

/// Every panel of the window, rendered to a PNG (AFC-707).
///
/// The window's real root, `FleetOverviewView`, is hosted in an `NSHostingView` on each
/// `MusterDestination`, at the window's default size (1160 x 760) and at its minimum
/// (`MusterWindowLayout.minWidth` x `MusterWindowLayout.minHeight`), in light and in dark.
/// The root reads its place and its theme from the defaults, so the test writes both keys
/// in this test process's own defaults (never the app's) and puts them back afterwards.
///
/// The five environment stores are fixtures:  the engine answers with a recorded
/// `status --json`, the server report is a recorded one, the services read answers from a
/// fake command runner, and every Ops run fails at once without starting a process.  No
/// store here starts a timer, a watcher or a run of its own.
///
/// Inert by default:  a few panels read through app singletons (`OpsController.shared`,
/// `FleetViewStore.shared`, `SeatActivityStore.shared`,
/// `ServerEavesdropperStatusStore.shared`) or build their own reader (`FleetSecrets()` in
/// Secrets and Recall Settings) from a `.task` when they appear.  None of them can reach
/// anything:  `InertProcess.swift` shadows `Process` in this bundle, so the scoped
/// Infisical reader, the recall token read, `ssh` for `eavesdropper-status --plan`, the
/// Seats panel's sources and
/// every other launch fail at once without starting, and `InertURLProtocol` fails every
/// request through `URLSession.shared`.  Those panels show their own could-not-read state,
/// which is the same on every Mac and in CI.  They may still read the Mac's own report files
/// under the home folder, read only.  Giving them fixture data instead of the failure state
/// needs an injection point in the views.  The Operator panel has one
/// (`OperatorPanelStore.testingShared`) and renders its seeded sample table below.
///
/// No pixel baselines.  It is still a layout gate:  every PNG must be written at the size
/// asked for, must not be one flat colour, and must keep the split view inside the window
/// (the AFC-616 overflow), and any of those fails the CI job.  The PNGs go to `MUSTER_PANEL_SNAPSHOT_DIR` when it is set
/// (`script/render_panels.sh` sets it through `TEST_RUNNER_`), else to a temporary folder.
@MainActor
final class PanelSnapshotTests: XCTestCase {
    enum Theme: String, CaseIterable {
        case light, dark

        var choice: ThemeChoice { self == .light ? .light : .dark }
        var appearance: NSAppearance? { NSAppearance(named: self == .light ? .aqua : .darkAqua) }
    }

    struct Size {
        let name: String
        let width: CGFloat
        let height: CGFloat
    }

    static let sizes = [
        Size(name: "default", width: 1160, height: 760),
        Size(name: "minimum", width: MusterWindowLayout.minWidth, height: MusterWindowLayout.minHeight),
    ]

    /// Every panel, or only those named in `MUSTER_PANEL_ONLY` (comma separated raw values),
    /// for a quick local look.  The count checks below still demand every panel, so a filtered
    /// run fails them on purpose and can never stand in for the whole set.
    static var destinations: [MusterDestination] {
        guard let only = ProcessInfo.processInfo.environment["MUSTER_PANEL_ONLY"], !only.isEmpty else {
            return MusterDestination.allCases
        }
        let names = Set(only.split(separator: ",").map { String($0).trimmingCharacters(in: .whitespaces) })
        return MusterDestination.allCases.filter { names.contains($0.rawValue) }
    }

    /// How long each panel gets to lay out and draw before it is captured.
    static let settle: TimeInterval = 0.6
    /// Far off every screen, so the host's window is never seen.
    static let offscreen: CGFloat = -30000
    /// How much taller than asked the window may come out at the minimum size.
    static let toolbarAllowance: CGFloat = 52

    func test_seat_list_control_light_and_dark() throws {
        let output = ProcessInfo.processInfo.environment["MUSTER_PANEL_SNAPSHOT_DIR"]
            .map { URL(fileURLWithPath: $0) } ?? FileManager.default.temporaryDirectory
        try FileManager.default.createDirectory(at: output, withIntermediateDirectories: true)
        let draft = #"["JET","CODEX","7-CUSTOM_1"]"#
        for dark in [false, true] {
            let control = ServerSeatListEditor(draft: .constant(draft),
                                               maxItems: 64, maxLength: 32)
                .padding(20).frame(width: 420, height: 260, alignment: .topLeading)
                .background(Color(nsColor: .windowBackgroundColor))
                .environment(\.colorScheme, dark ? .dark : .light)
            let hosting = NSHostingView(rootView: control)
            let frame = NSRect(x: 0, y: 0, width: 420, height: 260)
            let window = NSWindow(contentRect: frame.offsetBy(dx: Self.offscreen, dy: Self.offscreen),
                                  styleMask: [.borderless], backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            window.alphaValue = 0
            window.ignoresMouseEvents = true
            window.hasShadow = false
            defer { window.contentView = nil; window.orderOut(nil); window.close() }
            window.contentView = hosting
            window.setContentSize(frame.size)
            hosting.frame = frame
            window.orderBack(nil)
            window.layoutIfNeeded()
            RunLoop.main.run(until: Date().addingTimeInterval(Self.settle))
            window.layoutIfNeeded()
            hosting.layoutSubtreeIfNeeded()
            hosting.displayIfNeeded()
            let fields = Self.descendants(of: hosting).compactMap { $0 as? NSTextField }
                .filter { $0.isEditable }
            XCTAssertEqual(fields.map(\.stringValue), ["JET, CODEX, 7-CUSTOM_1"])
            let shown = try XCTUnwrap(fields.first).stringValue
            XCTAssertEqual(ServerSeatNames.draft(from: shown), draft)
            let bitmap = try XCTUnwrap(Self.capture(hosting, in: window, appearance: window.appearance))
            let png = try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
            XCTAssertGreaterThan(png.count, 5000)
            try png.write(to: output.appendingPathComponent("seat-list-\(dark ? "dark" : "light").png"))
        }
    }

    /// The menu behind the menu bar item,  with the seeded stores,  in light and dark:
    /// the words the owner reads in the dropdown are the words this renders.
    func test_menubar_content_light_and_dark() throws {
        let output = ProcessInfo.processInfo.environment["MUSTER_PANEL_SNAPSHOT_DIR"]
            .map { URL(fileURLWithPath: $0) } ?? FileManager.default.temporaryDirectory
        try FileManager.default.createDirectory(at: output, withIntermediateDirectories: true)
        let stores = try makeStores()
        for dark in [false, true] {
            let content = DriftMenuBarContent()
                .environmentObject(stores.store)
                .environmentObject(stores.monitor)
                .environmentObject(stores.admin)
                .environmentObject(stores.router)
                .environmentObject(stores.watch)
                .padding(8)
                .frame(width: 380, height: 660, alignment: .topLeading)
                .background(Color(nsColor: .windowBackgroundColor))
                .environment(\.colorScheme, dark ? .dark : .light)
            let hosting = NSHostingView(rootView: content)
            let frame = NSRect(x: 0, y: 0, width: 380, height: 660)
            let window = NSWindow(contentRect: frame.offsetBy(dx: Self.offscreen, dy: Self.offscreen),
                                  styleMask: [.borderless], backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            window.alphaValue = 0
            window.ignoresMouseEvents = true
            window.hasShadow = false
            defer { window.contentView = nil; window.orderOut(nil); window.close() }
            window.contentView = hosting
            window.setContentSize(frame.size)
            hosting.frame = frame
            window.orderBack(nil)
            window.layoutIfNeeded()
            RunLoop.main.run(until: Date().addingTimeInterval(Self.settle))
            window.layoutIfNeeded()
            hosting.layoutSubtreeIfNeeded()
            hosting.displayIfNeeded()
            let bitmap = try XCTUnwrap(Self.capture(hosting, in: window, appearance: window.appearance))
            let png = try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
            XCTAssertGreaterThan(png.count, 5000)
            try png.write(to: output.appendingPathComponent("menubar-\(dark ? "dark" : "light").png"))
        }
    }

    /// Show the seeded table in the space it has beside the widest sidebar. A full-width
    /// standalone panel could hide the fact that the real window clips the trailing columns.
    func test_operator_seeded_table_light_and_dark() throws {
        OperatorPanelStore.testingShared = Self.seededOperatorStore()
        OperatorRouterHealthStore.testingShared = Self.seededRouterHealthStore()
        defer {
            OperatorPanelStore.testingShared = nil
            OperatorRouterHealthStore.testingShared = nil
        }

        let width = MusterWindowLayout.minWidth - MusterWindowLayout.sidebarMaxWidth - 4
        let size = CGSize(width: width, height: 1440)
        for theme in Theme.allCases {
            try renderFixture(OperatorPanelView(), size: size, theme: theme, name: "operator-seeded") { hosting in
                let table = Self.descendants(of: hosting).compactMap { $0 as? NSScrollView }.first {
                    ($0.documentView?.frame.width ?? 0) > $0.contentView.bounds.width + 40
                }
                let scroll = try XCTUnwrap(table, "the chat table has no room to scroll to trailing columns")
                let document = try XCTUnwrap(scroll.documentView)
                let end = document.frame.width - scroll.contentView.bounds.width
                scroll.contentView.scroll(to: CGPoint(x: end, y: scroll.contentView.bounds.minY))
                scroll.reflectScrolledClipView(scroll.contentView)
                XCTAssertEqual(scroll.contentView.bounds.minX, end, accuracy: 2)
                scroll.contentView.scroll(to: CGPoint(x: 0, y: scroll.contentView.bounds.minY))
                scroll.reflectScrolledClipView(scroll.contentView)
            }
        }
    }

    func test_filtered_apps_and_work_in_a_narrow_pane() async throws {
        let now = ISO8601DateFormatter().string(from: Date())
        let json = """
        {
          "schemaVersion": 1, "tool": "fleet-view", "command": "status", "host": "mac",
          "generatedAt": "\(now)",
          "summary": { "lanes": 2, "pullRequests": 2, "claims": 1, "overallVerdict": "FAIL" },
          "requestCounts": { "github": 2, "linear": 1, "githubMax": 60, "linearMax": 30 },
          "sections": {
            "lanes": { "state": "OK", "reason": "2 lanes", "items": [
              { "repo": "Sample-Muster", "lane": "review-navigation", "seat": "SAMPLE",
                "branch": "sample/keyboard-navigation", "dirtyFiles": 2, "ageSeconds": 60, "state": "OK" },
              { "repo": "Other-App", "lane": "other", "seat": "SAMPLE",
                "branch": "sample/other", "dirtyFiles": 0, "ageSeconds": 120, "state": "OK" }
            ] },
            "pullRequests": { "state": "OK", "reason": "2 pull requests", "items": [
              { "repo": "Example/Sample-Muster", "number": 21, "title": "Improve navigation",
                "branch": "sample/keyboard-navigation", "seat": "SAMPLE", "blocker": "review",
                "severity": "action", "state": "DRIFT", "url": "https://example.com/example-pr-21" },
              { "repo": "Example/Other-App", "number": 12, "title": "Other work",
                "branch": "sample/other", "seat": "SAMPLE", "blocker": "ready", "state": "OK" }
            ] },
            "claims": { "state": "OK", "reason": "1 claim", "items": [
              { "identifier": "SM-42", "title": "Muster navigation review", "seat": "SAMPLE",
                "ageSeconds": 300, "expired": false, "url": "https://example.com/example-claim-42" }
            ] }
          }
        }
        """
        let envelope = try JSONDecoder().decode(FleetViewEnvelope.self, from: Data(json.utf8))
        let registry = Data("""
        {
          "owner": "Example", "codeRoot": "/example/Code", "appsRoot": "/example/apps",
          "apps": [
            { "repo": "Sample-Muster", "acronym": "SM", "displayName": "Sample Muster",
              "codeDir": "Sample-Muster", "kind": "product" },
            { "repo": "Other-App", "acronym": "OT", "displayName": "Other App",
              "codeDir": "Other-App", "kind": "product" }
          ],
          "seats": []
        }
        """.utf8)
        let stores = try makeStores()
        let reading = FleetViewStore(loader: .init(
            loadView: { envelope },
            readTools: { FleetToolsReading() },
            readRegistry: { _, output, _ in
                FleetRegistryReader.build(from: registry, viewOutput: output, pathExists: { _ in false })
            }
        ))
        await reading.refresh(engineRoot: stores.store.engineRoot)
        XCTAssertEqual(reading.registrySummary.apps.count, 2)
        XCTAssertEqual(reading.envelope?.sections.lanes.items.count, 2)

        let filter = FleetViewFilter(query: "muster")
        let width = MusterWindowLayout.minWidth - MusterWindowLayout.sidebarMaxWidth - 4
        for theme in Theme.allCases {
            try renderFixture(
                FleetView(reading: reading, initialFilter: filter).environmentObject(stores.store),
                size: CGSize(width: width, height: 880), theme: theme, name: "apps-work-filtered"
            )
        }
    }

    func test_quick_open_light_and_dark() throws {
        let attention = [
            MusterDestination.services: PanelAttention(badge: "2", words: "2 Mac services need attention"),
            .serverStatus: PanelAttention(badge: "?", words: "Server status not known")
        ]
        for theme in Theme.allCases {
            try renderFixture(QuickOpenView(attention: attention) { _ in },
                              size: CGSize(width: 500, height: 420), theme: theme, name: "quick-open")
        }
    }

    func test_startup_and_recent_report_states_light_and_dark() throws {
        let agents = try JSONDecoder().decode([MacAgent].self, from: Data("""
        [
          {"label":"example.running","installed":true,"loaded":true,"pid":42,"lastExitStatus":1,"controllable":true},
          {"label":"example.failed","installed":true,"loaded":false,"controllable":true},
          {"label":"example.scheduled","installed":true,"loaded":true,"lastExitStatus":0,"controllable":true},
          {"label":"example.optional","installed":false,"loaded":false,"controllable":true},
          {"label":"example.unread","installed":true,"loaded":false,"controllable":true,"error":"timeout"}
        ]
        """.utf8))
        let now = Date()
        var health = WorkerHealthReading()
        health.path = "~/Example/worker-health.json"
        health.generatedAt = now
        health.isCurrent = true
        health.state = .unproven
        health.checkIssue = .signingKeyUnavailable
        let allowlist = OpsAllowlist(macAgents: agents.map { .init(name: $0.label, actions: ["start", "stop", "restart"]) })

        for theme in Theme.allCases {
            try renderFixture(
                MusterGeneralPane(launchesAtLogin: .constant(true), loginItemNeedsApproval: true,
                                  loginItemProblem: nil, keepServicesRunning: .constant(true), openLoginItems: {}),
                size: CGSize(width: MusterSettingsLayout.paneWidth, height: MusterSettingsLayout.paneHeight),
                theme: theme, name: "general-startup-approval"
            )
            try renderFixture(
                OperationsView(part: .agents).currentAgentRows(agents, allowlist: allowlist).padding(18),
                size: CGSize(width: 840, height: 275), theme: theme, name: "background-agent-review"
            )
            try renderFixture(
                FleetHostsView().workerHealthCard(health, now: now).padding(18),
                size: CGSize(width: 720, height: 220), theme: theme, name: "worker-health-not-checked"
            )
        }
    }

    private func renderFixture<Content: View>(
        _ content: Content, size: CGSize, theme: Theme, name: String,
        inspect: (NSView) throws -> Void = { _ in }
    ) throws {
        let output = try Self.outputDirectory()
        let view = content
            .frame(width: size.width, height: size.height)
            .background(Color(nsColor: .windowBackgroundColor))
            .environment(\.colorScheme, theme == .light ? .light : .dark)
        let hosting = NSHostingView(rootView: view)
        let frame = NSRect(origin: .zero, size: size)
        let window = NSWindow(contentRect: frame.offsetBy(dx: Self.offscreen, dy: Self.offscreen),
                              styleMask: [.borderless], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.appearance = theme.appearance
        window.alphaValue = 0
        window.ignoresMouseEvents = true
        window.hasShadow = false
        defer { window.contentView = nil; window.orderOut(nil); window.close() }
        window.contentView = hosting
        window.setContentSize(frame.size)
        hosting.frame = frame
        window.orderBack(nil)
        window.layoutIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(Self.settle))
        window.layoutIfNeeded()
        hosting.layoutSubtreeIfNeeded()
        hosting.displayIfNeeded()

        let label = "\(name)-\(theme.rawValue)"
        let bitmap = try XCTUnwrap(Self.capture(hosting, in: window, appearance: window.appearance),
                                   "\(label): no bitmap")
        XCTAssertFalse(Self.isOneColour(bitmap), "\(label): the render is one flat colour")
        let png = try XCTUnwrap(bitmap.representation(using: .png, properties: [:]), "\(label): no PNG")
        try png.write(to: output.appendingPathComponent("\(label).png"))
        print("PROBE panel-snapshot \(label) px=\(bitmap.pixelsWide)x\(bitmap.pixelsHigh) bytes=\(png.count)")
        try inspect(hosting)
    }

    private var savedDestination: Any?
    private var savedTheme: Any?
    private var scratch: URL!

    override func setUpWithError() throws {
        // The test host never comes forward:  an accessory app has no Dock icon and is never
        // made active by this test, and every window below is borderless (it cannot become
        // key), fully transparent, ignores the mouse, sits far off every screen and is only
        // ever ordered to the back.  Nothing here calls activate or orderFront.
        NSApplication.shared.setActivationPolicy(.accessory)
        let defaults = UserDefaults.standard
        savedDestination = defaults.object(forKey: MusterSettings.sidebarSelectionDefaultsKey)
        savedTheme = defaults.object(forKey: MusterSettings.themeDefaultsKey)
        scratch = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("muster-panel-fixtures-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: scratch, withIntermediateDirectories: true)
        URLProtocol.registerClass(InertURLProtocol.self)
        _ = Process.takeAttempts()
    }

    override func tearDownWithError() throws {
        let defaults = UserDefaults.standard
        for (key, saved) in [(MusterSettings.sidebarSelectionDefaultsKey, savedDestination),
                             (MusterSettings.themeDefaultsKey, savedTheme)] {
            if let saved { defaults.set(saved, forKey: key) } else { defaults.removeObject(forKey: key) }
        }
        if let scratch { try? FileManager.default.removeItem(at: scratch) }
        URLProtocol.unregisterClass(InertURLProtocol.self)
    }

    // MARK: The inert switch

    /// The readers the Secrets and Recall panels build for themselves, and `ssh` through the
    /// Ops runner, fail without starting anything, and `URLSession.shared` never leaves the Mac.
    func testPanelReadersCannotStartAProcessOrReachTheNetwork() async throws {
        XCTAssertThrowsError(try FleetSecrets().secretNamesGrouped(paths: ["/"]))
        XCTAssertThrowsError(try FleetSecrets().doctorReport())
        let ssh = OpsInvocation(executable: "/usr/bin/ssh", arguments: ["example.invalid", "true"],
                                workingDirectory: "/", environment: [:], timeout: 5)
        do {
            _ = try await OpsProcessRunner().run(ssh)
            XCTFail("the Ops runner started ssh")
        } catch {}
        let tried = Process.takeAttempts().map { URL(fileURLWithPath: $0).lastPathComponent }
        XCTAssertEqual(tried, ["python3", "python3", "ssh"])

        do {
            _ = try await URLSession.shared.data(from: URL(string: "https://example.invalid/")!)
            XCTFail("URLSession.shared reached the network")
        } catch let error as URLError {
            XCTAssertEqual(error.code, .notConnectedToInternet)
        }
    }

    /// A flat bitmap is one colour;  one pixel of another colour anywhere makes it a panel.
    func testOneColourCheckSeesASinglePixel() throws {
        let rep = try XCTUnwrap(NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 300, pixelsHigh: 200,
                                                 bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
                                                 isPlanar: false, colorSpaceName: .deviceRGB,
                                                 bytesPerRow: 0, bitsPerPixel: 0))
        let data = try XCTUnwrap(rep.bitmapData)
        for i in 0..<(rep.bytesPerRow * rep.pixelsHigh) { data[i] = 0xFF }
        XCTAssertTrue(Self.isOneColour(rep))
        data[137 * rep.bytesPerRow + 211 * 4] = 0x00
        XCTAssertFalse(Self.isOneColour(rep))
    }

    // MARK: The test

    func testEveryPanelRendersInBothThemesAtBothSizes() throws {
        let output = try Self.outputDirectory()
        let stores = try makeStores()
        var written: [String: [URL]] = [:]

        for size in Self.sizes {
            let folder = output.appendingPathComponent(size.name, isDirectory: true)
            try? FileManager.default.removeItem(at: folder)
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            for theme in Theme.allCases {
                for destination in Self.destinations {
                    let url = folder.appendingPathComponent("\(destination.rawValue)-\(theme.rawValue).png")
                    try render(destination, theme: theme, size: size, stores: stores, to: url)
                    written[size.name, default: []].append(url)
                }
            }
        }

        // One PNG per panel per theme, at each size, and nothing else in the folder.
        for size in Self.sizes {
            let folder = output.appendingPathComponent(size.name, isDirectory: true)
            let pngs = try FileManager.default.contentsOfDirectory(atPath: folder.path)
                .filter { $0.hasSuffix(".png") }
            XCTAssertEqual(pngs.count, MusterDestination.allCases.count * Theme.allCases.count,
                           "\(size.name):  one PNG per MusterDestination per theme")
            XCTAssertEqual(written[size.name]?.count, MusterDestination.allCases.count * Theme.allCases.count)
        }
        // Every launch a panel tried was stopped before it started:  list them for the log.
        let blocked = Set(Process.takeAttempts().map { URL(fileURLWithPath: $0).lastPathComponent })
        print("PROBE panel-snapshots blocked-launches=\(blocked.sorted().joined(separator: ","))")
        print("PROBE panel-snapshots dir=\(output.path) count=\(written.values.map(\.count).reduce(0, +))")
    }

    /// The fixture the operator panel renders with:  chats across seats, platforms, hosts and
    /// repos, so the seats table, its Title column, the Seat and Repo multi-select filters and
    /// the title search all have real rows.  This is sample data:  a chat with no repo keeps the
    /// registry's unknown, exactly as the panel shows one it cannot place.
    static func seededOperatorStore() -> OperatorPanelStore {
        let sessions = OperatorSessionsDocument(
            generatedAtText: "2026-12-01T05:58:12Z",
            activeCount: 8,
            closedCount: 177,
            truncated: false,
            dropped: 0,
            sessions: [
                OperatorSession(
                    seat: "ECHO", letter: "AK", generation: 2, platform: "cursor",
                    title: "Echo mail relay cutover and Zulip env rename",
                    project: "AI-Fleet-Coordinator",
                    host: "server", hostCode: "S", status: "active", wake: "code-supported",
                    registeredAt: "2026-11-30T18:12:44Z", lastSeenAt: "2026-12-01T05:41:09Z"),
                OperatorSession(
                    seat: "WISE", letter: "B", generation: 1, platform: "zcode",
                    title: "Morning briefing pipeline review",
                    project: "AI-Fleet-Coordinator",
                    host: "mac", hostCode: "M", status: "active", wake: "unknown",
                    registeredAt: "2026-11-29T14:02:31Z", lastSeenAt: "2026-12-01T05:12:57Z"),
                OperatorSession(
                    seat: "JET", letter: "TQ", generation: 3, platform: "claude",
                    title: "Muster operator panel seat and repo filters",
                    project: "AI-Fleet-Coordinator",
                    host: "mac", hostCode: "M", status: "active", wake: "none",
                    registeredAt: "2026-11-30T21:47:03Z", lastSeenAt: "2026-12-01T04:58:20Z",
                    issues: ["AFC-835"]),
                OperatorSession(
                    seat: "MA", letter: "C", generation: 1, platform: "cursor",
                    title: "BotFleet native export publication",
                    project: "BotFleet",
                    host: "cloud", hostCode: "C", status: "active", wake: "code-supported",
                    registeredAt: "2026-11-28T09:31:15Z", lastSeenAt: "2026-12-01T03:26:48Z"),
                OperatorSession(
                    seat: "ZC", letter: "D", generation: 1, platform: "zcode",
                    title: "Read-only audit of the uncommitted checkout state",
                    host: "server", hostCode: "S", status: "active", wake: "unknown",
                    registeredAt: "2026-11-30T11:05:39Z", lastSeenAt: "2026-12-01T02:14:02Z"),
                OperatorSession(
                    seat: "CODEX", letter: "E", generation: 1, platform: "codex",
                    title: "HogHunter project handoff",
                    host: "mac", hostCode: "M", status: "active", wake: "none",
                    registeredAt: "2026-11-27T16:44:51Z", lastSeenAt: "2026-11-30T23:59:37Z"),
                OperatorSession(
                    seat: "ECHO", letter: "AL", generation: 1, platform: "cursor",
                    title: "Usage monitor weekly digest job",
                    project: "Usage-Monitor",
                    host: "cloud", hostCode: "C", status: "active", wake: "code-supported",
                    registeredAt: "2026-11-30T07:19:26Z", lastSeenAt: "2026-12-01T01:47:55Z"),
                OperatorSession(
                    seat: "WISE", letter: "F", generation: 2, platform: "minimax",
                    title: "Registry letter availability check",
                    project: "AI-Fleet-Coordinator",
                    host: "server", hostCode: "S", status: "active", wake: "unknown",
                    registeredAt: "2026-11-30T19:53:08Z", lastSeenAt: "2026-12-01T00:36:41Z",
                    issues: ["AFC-694"]),
            ])
        let fmt = ISO8601DateFormatter()
        fmt.formatOptions = [.withInternetDateTime]
        let refNow = Date()
        let statusUpdated = fmt.string(from: refNow.addingTimeInterval(-10))
        let generatedAt = fmt.string(from: refNow.addingTimeInterval(-15))
        let lastEventAt = fmt.string(from: refNow.addingTimeInterval(-20))
        let ranAt = fmt.string(from: refNow.addingTimeInterval(-300))
        let nextAt = fmt.string(from: refNow.addingTimeInterval(600))
        let linearSince = fmt.string(from: refNow.addingTimeInterval(-3600))
        let linearTick = fmt.string(from: refNow.addingTimeInterval(-90))
        let wake1At = fmt.string(from: refNow.addingTimeInterval(-240))
        let wake1ReceiptAt = fmt.string(from: refNow.addingTimeInterval(-237))
        let wake2At = fmt.string(from: refNow.addingTimeInterval(-540))

        let statusJSON = #"""
        {
          "schema": 1,
          "instance": "server",
          "generated_at": "\#(generatedAt)",
          "status_updated": "\#(statusUpdated)",
          "listener": { "status": "ok", "paused": false, "last_event_at": "\#(lastEventAt)" },
          "registry_sweep": {
            "ran_at": "\#(ranAt)",
            "ok": true,
            "checked": 12,
            "retired": 1,
            "held": 0,
            "feeds": [
              { "name": "cursor", "ok": true, "agents": 6 },
              { "name": "claude", "ok": true, "agents": 6 }
            ]
          },
          "registry_sweep_schedule": {
            "interval_minutes": 15,
            "stale_after_minutes": 30,
            "next_at": "\#(nextAt)"
          },
          "linear_comments": {
            "state": "running",
            "since": "\#(linearSince)",
            "last_tick": "\#(linearTick)",
            "created": 10,
            "updated": 4,
            "errors": 0
          },
          "seats": [
            {
              "seat": "ECHO",
              "session_count": 2,
              "wake": "wake-router",
              "routine": { "ready": true },
              "wake_outcomes_24h": { "delivered": 12, "undelivered": 0, "unknown": 0, "awaiting": 0 }
            },
            {
              "seat": "JET",
              "session_count": 1,
              "wake": "none",
              "routine": { "ready": false, "why": "not-routed" },
              "wake_outcomes_24h": { "delivered": 0, "undelivered": 1, "unknown": 0, "awaiting": 0 }
            },
            {
              "seat": "WISE",
              "session_count": 2,
              "wake": "wake-router",
              "routine": { "ready": true },
              "wake_outcomes_24h": { "delivered": 10, "undelivered": 0, "unknown": 0, "awaiting": 0 }
            }
          ]
        }
        """#
        let statusReading: ServerEavesdropperReading
        do {
            let statusDoc = try JSONDecoder().decode(ReducedEavesdropperStatus.self, from: Data(statusJSON.utf8))
            statusReading = .reading(statusDoc)
        } catch {
            XCTFail("Failed to decode seeded status fixture: \(error)")
            statusReading = .notRead("The seeded status fixture failed to decode.")
        }
        let wakesJSON = #"""
        {
          "schema": 1,
          "instance": "server",
          "window_hours": 24,
          "totals": { "recent": 2 },
          "seats": [
            {
              "seat": "ECHO",
              "recent": {
                "total": 1,
                "rows": [
                  {
                    "wake_id": "wk-101",
                    "state": "delivered",
                    "at": "\#(wake1At)",
                    "reason": "zulip mention",
                    "delivered": true,
                    "receipt_status": "delivered",
                    "receipt_at": "\#(wake1ReceiptAt)"
                  }
                ]
              }
            },
            {
              "seat": "JET",
              "recent": {
                "total": 1,
                "rows": [
                  {
                    "wake_id": "wk-102",
                    "state": "sent",
                    "at": "\#(wake2At)",
                    "reason": "channel reply",
                    "delivered": false,
                    "receipt_status": "undelivered"
                  }
                ]
              }
            }
          ]
        }
        """#
        let wakes: OperatorWakesDocument
        do {
            wakes = try JSONDecoder().decode(OperatorWakesDocument.self, from: Data(wakesJSON.utf8))
        } catch {
            XCTFail("Failed to decode seeded wakes fixture: \(error)")
            wakes = OperatorWakesDocument(windowHours: 24)
        }
        return OperatorPanelStore(
            statusRead: { statusReading },
            sessionsRead: { .read(sessions) },
            wakesRead: { .read(wakes) })
    }

    static func seededRouterHealthStore() -> OperatorRouterHealthStore {
        let routerJSON = #"""
        {
          "schema": 1,
          "instance": "server",
          "healthy": true,
          "truncated": false,
          "seats": [
            {
              "seat": "ECHO",
              "installed": true,
              "healthy": true,
              "delivery": true,
              "registry_configured": true,
              "mac_route": "configured",
              "reason": "ready"
            },
            {
              "seat": "WISE",
              "installed": true,
              "healthy": true,
              "delivery": true,
              "registry_configured": true,
              "mac_route": "configured",
              "reason": "ready"
            },
            {
              "seat": "JET",
              "installed": false,
              "healthy": false,
              "delivery": false,
              "registry_configured": true,
              "mac_route": "no-ssh-destination",
              "reason": "no_mac_route"
            }
          ]
        }
        """#
        let doc: OperatorRouterHealthDocument?
        do {
            doc = try JSONDecoder().decode(OperatorRouterHealthDocument.self, from: Data(routerJSON.utf8))
        } catch {
            XCTFail("Failed to decode seeded router health fixture: \(error)")
            doc = nil
        }
        return OperatorRouterHealthStore(read: {
            if let doc {
                return .read(doc)
            }
            return .unavailable("The seeded router health fixture failed to decode.")
        })
    }

    // MARK: Rendering

    private func render(_ destination: MusterDestination, theme: Theme, size: Size,
                        stores: Stores, to url: URL) throws {
        let started = Date()
        let defaults = UserDefaults.standard
        defaults.set(destination.rawValue, forKey: MusterSettings.sidebarSelectionDefaultsKey)
        defaults.set(theme.choice.rawValue, forKey: MusterSettings.themeDefaultsKey)

        // The operator panel renders with its seeded sample store, so the seats table, its
        // Title column and the Seat and Repo filters have rows;  every other destination is
        // unchanged.  The PNGs it writes are sample data, never the live fleet.
        OperatorPanelStore.testingShared = destination == .operator ? Self.seededOperatorStore() : nil
        OperatorRouterHealthStore.testingShared = destination == .operator ? Self.seededRouterHealthStore() : nil
        defer {
            OperatorPanelStore.testingShared = nil
            OperatorRouterHealthStore.testingShared = nil
        }

        let root = FleetOverviewView()
            .environmentObject(stores.store)
            .environmentObject(stores.monitor)
            .environmentObject(stores.admin)
            .environmentObject(stores.router)
            .environmentObject(stores.watch)
        let hosting = NSHostingView(rootView: root)
        let frame = NSRect(x: 0, y: 0, width: size.width, height: size.height)
        let window = NSWindow(contentRect: frame.offsetBy(dx: Self.offscreen, dy: Self.offscreen),
                              styleMask: [.borderless], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.appearance = theme.appearance
        window.alphaValue = 0
        window.ignoresMouseEvents = true
        window.hasShadow = false
        window.collectionBehavior = [.transient, .ignoresCycle, .stationary]
        defer {
            // Take the root out of the window before the next panel is built:  a root left alive
            // still follows the saved place (`.onChange(of: storedDestination)`) and writes its
            // own back, which showed one panel's content in another panel's PNG.
            window.contentView = nil
            window.orderOut(nil)
            window.close()
            RunLoop.main.run(until: Date().addingTimeInterval(0.05))
        }
        window.contentView = hosting
        window.setContentSize(frame.size)
        hosting.frame = frame
        // Ordered in behind every other window, off screen and transparent, so SwiftUI draws
        // it;  ordering to the back never activates the host or takes focus.
        window.orderBack(nil)
        window.layoutIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(Self.settle))
        window.layoutIfNeeded()
        hosting.layoutSubtreeIfNeeded()
        hosting.displayIfNeeded()

        let label = "\(destination.rawValue) \(theme.rawValue) \(size.name)"
        let bounds = hosting.bounds
        XCTAssertEqual(bounds.width, size.width, accuracy: 1, "\(label):  the window took another width")
        // At the minimum height the root's own minimum plus the split view's toolbar can ask for
        // a little more than the window's minimum, and the window grows to it, as the app's
        // window does (`.contentMinSize`).  The PNG is taken at the height actually granted.
        XCTAssertGreaterThanOrEqual(bounds.height, size.height - 1, "\(label):  the window is shorter than asked")
        XCTAssertLessThanOrEqual(bounds.height, size.height + Self.toolbarAllowance,
                                 "\(label):  the content grew the window by more than a toolbar")

        // The AFC-616 overflow:  the split view, and so both columns, inside the window.
        let splits = Self.descendants(of: hosting).compactMap { $0 as? NSSplitView }
        XCTAssertFalse(splits.isEmpty, "\(label):  no split view was laid out")
        for split in splits {
            let inHost = split.convert(split.bounds, to: hosting)
            XCTAssertTrue(bounds.insetBy(dx: -1, dy: -1).contains(inHost),
                          "\(label):  the split view [\(inHost)] leaves the window [\(bounds)]")
        }

        let rep = try XCTUnwrap(Self.capture(hosting, in: window, appearance: theme.appearance),
                                "\(label):  no bitmap")
        XCTAssertGreaterThan(rep.pixelsWide, 0, "\(label):  empty render")
        XCTAssertGreaterThan(rep.pixelsHigh, 0, "\(label):  empty render")
        XCTAssertFalse(Self.isOneColour(rep), "\(label):  the render is one flat colour")
        let png = try XCTUnwrap(rep.representation(using: .png, properties: [:]), "\(label):  no PNG")
        try png.write(to: url)
        print("PROBE panel-snapshot \(label) px=\(rep.pixelsWide)x\(rep.pixelsHigh) bytes=\(png.count) "
              + "seconds=\(String(format: "%.1f", Date().timeIntervalSince(started))) "
              + "splits=\(splits.map { NSStringFromRect($0.convert($0.bounds, to: hosting)) })")
    }

    /// The host drawn by `cacheDisplay` in the theme's appearance, over the theme's window
    /// background.  The window's background belongs to the window's frame, not its content
    /// view, so `cacheDisplay` alone leaves it transparent:  dark text then sits on a white
    /// page in a viewer.  Drawing the layer tree instead (`CALayer.render`) gave tiles out of
    /// order and no sidebar, so it is not used.  Known gap:  sidebar vibrancy is not drawn by
    /// `cacheDisplay`, so the sidebar's text reads dimmer in these PNGs than in the window.
    private static func capture(_ hosting: NSView, in window: NSWindow,
                                appearance: NSAppearance?) -> NSBitmapImageRep? {
        let bounds = hosting.bounds
        let drawing = appearance ?? NSAppearance.currentDrawing()
        guard let content = hosting.bitmapImageRepForCachingDisplay(in: bounds) else { return nil }
        drawing.performAsCurrentDrawingAppearance {
            hosting.cacheDisplay(in: bounds, to: content)
        }
        guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil,
                                         pixelsWide: content.pixelsWide, pixelsHigh: content.pixelsHigh,
                                         bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
                                         isPlanar: false, colorSpaceName: .deviceRGB,
                                         bytesPerRow: 0, bitsPerPixel: 0) else { return content }
        // The size in points first, so the context draws in points at the backing scale.
        rep.size = bounds.size
        guard let context = NSGraphicsContext(bitmapImageRep: rep) else { return content }
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        NSGraphicsContext.current = context
        drawing.performAsCurrentDrawingAppearance {
            NSColor.windowBackgroundColor.setFill()
            bounds.fill()
        }
        content.draw(in: bounds, from: .zero, operation: .sourceOver, fraction: 1,
                     respectFlipped: false, hints: nil)
        context.flushGraphics()
        return rep
    }

    private static func descendants(of view: NSView) -> [NSView] {
        view.subviews.flatMap { [$0] + descendants(of: $0) }
    }

    /// True when every pixel has the same colour:  a blank window, not a panel.
    ///
    /// It compares the raw bytes of every row with a row made of the first pixel, one `memcmp`
    /// per row, so no pixel is skipped (a thin divider or a line of text counts) and no
    /// `NSColor` is made per pixel.  A bitmap it cannot read that way (planar, or a pixel that
    /// is not whole bytes) falls back to `colorAt` on a grid about 100 samples across the short
    /// side plus the middle row and column, sampled every other pixel.
    static func isOneColour(_ rep: NSBitmapImageRep) -> Bool {
        let width = rep.pixelsWide, height = rep.pixelsHigh
        guard width > 0, height > 0 else { return true }
        let bytesPerPixel = rep.bitsPerPixel / 8
        if !rep.isPlanar, rep.bitsPerPixel % 8 == 0, bytesPerPixel > 0, let data = rep.bitmapData {
            let rowBytes = width * bytesPerPixel
            var reference = [UInt8](repeating: 0, count: rowBytes)
            for x in 0..<width {
                for byte in 0..<bytesPerPixel { reference[x * bytesPerPixel + byte] = data[byte] }
            }
            return reference.withUnsafeBytes { ref in
                (0..<height).allSatisfy { y in
                    memcmp(data + y * rep.bytesPerRow, ref.baseAddress!, rowBytes) == 0
                }
            }
        }
        let step = max(1, min(width, height) / 100)
        var points: [(Int, Int)] = []
        for y in stride(from: 0, to: height, by: step) {
            for x in stride(from: 0, to: width, by: step) { points.append((x, y)) }
        }
        for x in stride(from: 0, to: width, by: 2) { points.append((x, height / 2)) }
        for y in stride(from: 0, to: height, by: 2) { points.append((width / 2, y)) }
        var first: NSColor?
        for (x, y) in points {
            guard let colour = rep.colorAt(x: x, y: y) else { continue }
            if let first {
                if first != colour { return false }
            } else {
                first = colour
            }
        }
        return true
    }

    static func outputDirectory() throws -> URL {
        let environment = ProcessInfo.processInfo.environment
        let url: URL
        if let path = environment["MUSTER_PANEL_SNAPSHOT_DIR"], !path.isEmpty {
            url = URL(fileURLWithPath: path, isDirectory: true)
        } else {
            url = URL(fileURLWithPath: NSTemporaryDirectory())
                .appendingPathComponent("muster-panel-snapshots", isDirectory: true)
        }
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }

    // MARK: Fixture stores

    struct Stores {
        let store: FleetStore
        let monitor: DriftMonitor
        let admin: FleetAdmin
        let router: ServiceActionRouter
        let watch: PlaceWatch
    }

    private func makeStores() throws -> Stores {
        // The engine reads this checkout's own manifest and registry, read only, and answers
        // with the recorded two-seat status.
        let repoRoot = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        let envelope = try EnvelopeDecoder.decode(try Self.fixtureData("status_two_seats_live", "json"))
        let store = FleetStore(
            location: EngineLocation(root: repoRoot, interpreter: URL(fileURLWithPath: "/usr/bin/python3")),
            runEngine: { _, completion in
                completion(EngineRun(envelope: envelope, exitCode: 0, standardError: "",
                                     failure: nil, timedOut: false))
            },
            refreshOnStart: false
        )
        store.refresh()

        let monitor = DriftMonitor(
            grid: store,
            notifier: QuietNotifier(),
            history: DriftHistoryStore(url: scratch.appendingPathComponent("drift-history.json")),
            watcher: StillWatcher(),
            scheduler: NeverScheduler(),
            ticker: StillTicker(),
            wake: StillWake(),
            home: scratch
        )

        let commands = FixtureCommands()
        let startup = StartupPolicy(home: scratch, commands: commands, uid: 501, environment: [:])
        let api = ControlAPI(baseURL: URL(string: "http://127.0.0.1:9")!)
        let control = FleetServiceControl(
            pm2: PM2Client(commands: commands, nodePath: "/usr/bin/node", pm2Path: "/usr/bin/pm2"),
            startup: startup,
            mcpServer: nil,
            stopServer: {}
        )
        let controller = OpsController(
            runner: FailingOpsRunner(),
            makeBuilder: { OpsCommandBuilder(repoRoot: URL(fileURLWithPath: "/example/repo"),
                                             home: URL(fileURLWithPath: "/example/home"),
                                             sshAuthSocket: nil) },
            auditURL: nil,
            checksInstall: false
        )
        let admin = FleetAdmin(
            control: control,
            startup: startup,
            presence: ServerPresenceProbe(port: 9, connect: { _ in .absent }),
            api: api,
            stopWait: ServerPortWait(attempts: 1, interval: 0),
            startWait: ServerPortWait(attempts: 1, interval: 0),
            refreshInterval: nil,
            runsCompleted: Empty<Int, Never>().eraseToAnyPublisher()
        )
        let allowlist = try Self.fixtureURL("ops_allowlist", "json")
        let router = ServiceActionRouter(
            admin: admin,
            controller: controller,
            readAllowlist: { OpsAllowlist.read(at: allowlist) },
            confirm: { _ in false },
            notifier: QuietNotifier(),
            settleDelay: 0
        )
        let serverReport = try Self.fixtureURL("server_status_current", "json")
        let watch = PlaceWatch(
            readStatus: { ServerStatusReportReader.read(at: serverReport, now: Date()) },
            readTools: { FleetToolsReading() },
            runner: FailingOpsRunner(),
            makeBuilder: { OpsCommandBuilder(repoRoot: URL(fileURLWithPath: "/example/repo"),
                                             home: URL(fileURLWithPath: "/example/home"),
                                             sshAuthSocket: nil) },
            interval: nil,
            controller: controller
        )
        watch.readNow()
        // The engine's answer and the server report land on the main queue.
        RunLoop.main.run(until: Date().addingTimeInterval(0.5))
        return Stores(store: store, monitor: monitor, admin: admin, router: router, watch: watch)
    }

    private final class Locator {}

    static func fixtureURL(_ name: String, _ ext: String) throws -> URL {
        try XCTUnwrap(Bundle(for: Locator.self).url(forResource: name, withExtension: ext),
                      "missing fixture \(name).\(ext)")
    }

    static func fixtureData(_ name: String, _ ext: String) throws -> Data {
        try Data(contentsOf: try fixtureURL(name, ext))
    }
}

// MARK: Fakes:  nothing here starts a process, a timer or a watcher.

private struct QuietNotifier: ApplyNotifying {
    func post(title: String, body: String) async {}
}

private struct PanelFixtureError: Error {}

/// Every Ops run fails at once, so no `ssh` or helper starts.
private struct FailingOpsRunner: OpsRunning {
    func run(_ invocation: OpsInvocation) async throws -> OpsProcessResult { throw PanelFixtureError() }
}

/// The Mac's service reads:  launchctl lists one service and pm2 lists none.
private final class FixtureCommands: CommandRunning {
    func run(_ executable: String, _ arguments: [String]) throws -> String {
        if executable == "/bin/launchctl", arguments == ["list"] {
            return "PID\tStatus\tLabel\n-\t0\tother.service"
        }
        if executable == "/usr/sbin/sysctl" { return "panel-fixture-boot" }
        if arguments.contains("jlist") { return "[]" }
        return ""
    }
}

private final class StillWatcher: DriftWatching {
    func arm(_ watches: [DriftWatchList.Watch], onChange: @escaping ([URL]) -> Void) -> [DriftWatchList.Watch] { [] }
    func disarm(_ watches: [DriftWatchList.Watch]) {}
    var startedWatches: [DriftWatchList.Watch] { [] }
    func stop() {}
}

private final class NeverScheduler: DriftScheduling {
    func schedule(after delay: TimeInterval, work: @escaping () -> Void) -> DriftScheduledWork {
        NeverWork()
    }
}

private final class NeverWork: DriftScheduledWork {
    func cancel() {}
}

private final class StillTicker: DriftTicking {
    func start(interval: TimeInterval, work: @escaping () -> Void) {}
    func stop() {}
}

private final class StillWake: DriftWakeObserving {
    func start(onWake: @escaping () -> Void) {}
    func stop() {}
}
