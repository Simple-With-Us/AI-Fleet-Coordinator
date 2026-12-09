import AppKit
import SwiftUI

/// The window's root:  the sidebar's places in one detail column, over one shared run.
///
/// The sidebar names every panel the window holds, which the tab bar it replaced did
/// not:  at the window's usual width the tabs past the first few folded into an
/// overflow menu, and a panel inside it was a panel the owner had to know to look for.
///
/// The sidebar files each panel under the place its data and actions live, The Mac, The
/// Server or Across The Fleet, and the files come from `MusterDestination.place` alone,
/// so a heading can never hold a panel that belongs to another machine.
struct FleetOverviewView: View {
    @EnvironmentObject private var store: FleetStore
    @EnvironmentObject private var monitor: DriftMonitor
    @EnvironmentObject private var admin: FleetAdmin
    @EnvironmentObject private var watch: PlaceWatch
    @EnvironmentObject private var router: ServiceActionRouter
    @AppStorage(MusterSettings.themeDefaultsKey) private var theme = ThemeChoice.defaultChoice
    @AppStorage(MusterSettings.sidebarSelectionDefaultsKey) private var storedDestination = MusterDestination.overview.rawValue
    @State private var destination: MusterDestination
    /// The filter an Overview card asked the grid to open on,  held by this window only.
    @State private var gridRequest: GridStateFilter?
    /// Whether Quick Open is showing.  The Go menu's Quick Open reaches it by the focused scene.
    @State private var quickOpenShown = false

    init() {
        let saved = UserDefaults.standard.string(forKey: MusterSettings.sidebarSelectionDefaultsKey)
        let restored = MusterDestination.restored(from: saved)
        if let saved, MusterDestination(rawValue: saved) == nil {
            // Heal a spelling this app no longer names, so the fallback runs once
            // instead of on every launch.
            UserDefaults.standard.set(restored.rawValue, forKey: MusterSettings.sidebarSelectionDefaultsKey)
        }
        _destination = State(initialValue: restored)
    }

    /// The window's size is the window's own, and not the natural height of whichever panel is
    /// showing.  PR 1414 recorded panels asking for 1449 points (Tools And Worker Health) and
    /// 1345 (Seats).  In PR 1442's test harness the 1449 came from the place strip's line
    /// measured at zero width (a 1344-point strip), not from the panel's content;  PR 1442 did
    /// not measure the Seats figure.  The root frame (`musterWindowSize`) keeps the window's
    /// minimum, wide enough for every panel's columns and short enough for any laptop screen,
    /// so the window never grows to a panel's natural height, and it holds the split view to
    /// the window's top.
    ///
    /// The owner's November 6 report (AFC-616) was both columns' first rows sitting above the
    /// window's top, under the title bar, with no way to scroll to them.  PR 1442 reproduced
    /// this in a test harness, and its 1085-point split view matches the column height saved
    /// on the owner's Mac:  text with a vertical `fixedSize` outside the panel's ScrollView
    /// (for example the place strip's line before AFC-616, a failure banner's reason, or the
    /// label above Apps & Work's list), measured at zero width, claimed a minimum taller than
    /// the window, and the split view grew to it.  The column cap (`musterColumnHeight`) on
    /// both columns is the fix.  `MusterWindowLayoutTests` hosts `MusterMainSplit` with
    /// `musterWindowSize`, so it fails if either stops doing its part, but it does not compile
    /// this view:  keep both here.
    var body: some View {
        splitView
            .musterWindowSize()
    }

    private var splitView: some View {
        let menu = MachineMenu(MachineMenuInputs(admin: admin, monitor: monitor, watch: watch, router: router))
        let attention = attentionCounts(menu: menu)
        // MusterMainSplit caps both columns (musterColumnHeight) and sets the sidebar's widths.
        return MusterMainSplit {
            List(selection: $destination) {
                Section {
                    sidebarRow(.overview, attention: attention[.overview])
                }
                ForEach(MusterDestination.sidebarPlaces, id: \.sectionHeading) { place in
                    Section(place.sectionHeading) {
                        ForEach(MusterDestination.listed(under: place)) { sidebarRow($0, attention: attention[$0]) }
                    }
                }
            }
            .navigationTitle("Muster")
        } detail: {
            VStack(spacing: 0) {
                if let place = destination.place {
                    PlaceStrip(place: place, source: destination.sourceLine(sourceInputs))
                    Divider()
                }
                if destination.usesSeatCheckResults {
                    seatCheckDiagnostics
                }
                detail(menu: menu, attention: attention)
                // The fix activity describes the run and its cells, so it sits under the
                // two places that read those cells and nowhere else.  The footer, with
                // the command the app ran, is the grid's alone:  the Overview shows the
                // verdict once, in its own words.
                if destination == .overview || destination == .complianceGrid {
                    Divider()
                    ApplyActivityView()
                }
                if destination == .complianceGrid {
                    footer
                }
            }
            .navigationTitle(destination.title)
            .navigationSubtitle(destination.subtitle)
            .toolbar {
                ToolbarItem {
                    Button("Quick Open…", systemImage: "magnifyingglass") {
                        guard !MusterWindow.hasSheet else { return }
                        quickOpenShown = true
                    }
                    .labelStyle(.iconOnly)
                    .help("Quick Open (⌘K)")
                }
                // The other panels keep a refresh button for their own source of data.
                if destination == .overview || destination == .complianceGrid {
                    ToolbarItem {
                        Button {
                            store.refresh()
                        } label: {
                            Label("Check Seat Setup", systemImage: "checkmark.shield")
                        }
                        .disabled(store.phase == .running || store.engineLocation == nil)
                        .help("Checks the seats' setup on the Mac again.")
                    }
                }
            }
        }
        .preferredColorScheme(theme.colorScheme)
        // The plan sheet hangs off the window root,  so the apply flow can present a
        // plan from any view that holds a red cell.
        .applyPlanSheet()
        // The operations sheet hangs off the root the same way,  so every panel that starts
        // an action shares one plan,  one Touch ID question and one action in flight.
        .opsActionSheet()
        .focusedSceneValue(\.quickOpenShown, $quickOpenShown)
        .sheet(isPresented: $quickOpenShown) {
            QuickOpenView(attention: attention) { chosen in
                destination = chosen
            }
        }
        .onChange(of: destination) { _, chosen in
            storedDestination = chosen.rawValue
            // A card's request is for the visit it started,  and no later one.
            if chosen != .complianceGrid { gridRequest = nil }
        }
        // The menu chooses a place by writing the saved one,  so an open window follows it.
        .onChange(of: storedDestination) { _, saved in
            let chosen = MusterDestination.restored(from: saved)
            if chosen != destination { destination = chosen }
        }
        .background(MusterWindowTracker())
    }

    @ViewBuilder
    private var seatCheckDiagnostics: some View {
        if case .failed(let reason) = store.phase {
            SeatCheckDiagnostic(
                title: store.engineLocation == nil ? "Seat Check Needs A Fleet Checkout" : "Seat Check Failed",
                reason: reason,
                retry: store.engineLocation == nil ? nil : { store.refresh() }
            )
        }
        if let problem = store.manifestProblem {
            SeatCheckDiagnostic(title: "Seat Manifest Could Not Be Read", reason: problem)
        }
        if let problem = store.registryProblem {
            SeatCheckDiagnostic(title: "Seat Registry Could Not Be Read", reason: problem)
        }
    }

    /// One set of badges from the loaded data, for the sidebar and Quick Open.
    private func attentionCounts(menu: MachineMenu) -> [MusterDestination: PanelAttention] {
        var counts: [MusterDestination: PanelAttention] = [:]
        if isSeatCheckCurrent, let redCount = monitor.redCount {
            if redCount > 0 {
                counts[.complianceGrid] = PanelAttention(
                    badge: "\(redCount)",
                    words: redCount == 1 ? "1 red cell" : "\(redCount) red cells"
                )
            }
        } else {
            counts[.complianceGrid] = PanelAttention(badge: "?", words: "Seat check is unavailable or out of date.")
        }
        if let badge = SidebarBadges.services(admin.entries, pm2Answered: admin.pm2Answered ?? true,
                                              readAt: admin.lastReadAt, now: watch.now) {
            let current = SidebarBadges.readIsCurrent(readAt: admin.lastReadAt, now: watch.now)
            counts[.services] = PanelAttention(badge: badge, words: SidebarBadges.servicesWords(badge, readIsCurrent: current))
        }
        if let badge = PlaceHealthWords.badge(menu.server.health) {
            counts[.serverStatus] = PanelAttention(badge: badge, words: PlaceHealthWords.sentence(menu.server.health))
        }
        if let agentAttention = SidebarBadges.macAgents(watch.macServices, now: watch.now) {
            counts[.macAgents] = agentAttention
        }
        return counts
    }

    /// What the window knows about each panel's source,  for the line under its badge.
    private var sourceInputs: PlaceSourceInputs {
        PlaceSourceInputs(
            servicesReadAt: admin.lastReadAt,
            serverStatus: watch.status,
            seatCheckAt: store.generatedAt
        )
    }

    /// One place in the sidebar,  with the badge its own reader gives,  or none.
    private func sidebarRow(_ place: MusterDestination, attention: PanelAttention?) -> some View {
        // One view for every row, with the tag outermost:  the list selects by the tag it finds
        // on the row, so a row with a badge and a row without one are built the same way.
        Label(place.title, systemImage: place.systemImage)
            .badge(attention.map { Text($0.badge) })
            .modifier(BadgeWords(words: attention?.words))
            .tag(place)
    }

    private var isSeatCheckCurrent: Bool {
        RunVerdict.isCurrent(lastTrustedAt: monitor.lastTrustedRunAt, now: watch.now)
    }

    @ViewBuilder
    private func detail(menu: MachineMenu, attention: [MusterDestination: PanelAttention]) -> some View {
        switch destination {
        case .overview:
            OverviewView(menu: menu, attention: attention,
                         selection: $destination, gridRequest: $gridRequest)
        case .complianceGrid:
            FleetGridView(request: $gridRequest)
        case .appsAndWork:
            FleetView()
        case .seats:
            SeatActivityView()
        case .driftHistory:
            DriftHistoryView()
        case .services:
            FleetServicesPanel(openServerOperator: { destination = .operator })
        case .macAgents:
            OperationsView(part: .agents)
        case .operator:
            OperatorPanelView(openControls: { destination = .controls })
        case .controls:
            ControlsView()
        case .seatDetail:
            SeatSetupView()
        case .serverStatus:
            ServerStatusPanel(openServerOperator: { destination = .operator },
                              openMacAgents: { destination = .macAgents })
        case .serverResourceLimits:
            ResourceLimitsView(
                readPolicy: { await OpsResourcePolicyReader().read() },
                onReviewChange: { field, value, revision in
                    OpsController.shared.plan(.serverResource(field: field, value: value, revision: revision))
                }
            )
        case .serverUpdates:
            OperationsView(part: .updates)
        case .hosts:
            FleetHostsView()
        case .appProcesses:
            AppProcessesView()
        case .virtualMachines:
            VirtualMachinesView()
        case .bearers:
            BearersView()
        case .actionHistory:
            OperationsView(part: .history)
        }
    }

    /// The bar under the grid:  the verdict, the command the app ran, and the clock.
    private var footer: some View {
        let isCurrent = isSeatCheckCurrent
        let verdict = RunVerdict.make(phase: store.phase, verdict: store.summary?.overallVerdict, isCurrent: isCurrent)
        return VStack(spacing: 0) {
            Divider()
            HStack(spacing: 14) {
                RunVerdictLabel(verdict: verdict, font: .system(size: 11, weight: .semibold))
                    // The footer's verdict is the grid's PASS,  and the tooltip says what that is.
                    // Only a verdict the engine returned has a meaning to state,  as the overview says.
                    .help(verdictHelp(isCurrent: isCurrent))
                if isCurrent, let failing = RunVerdict.failingText(store.summary) {
                    Text(failing)
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                }
                Divider().frame(height: 14)
                // Plain words in the bar;  the raw command the app ran is in the tooltip
                // and one click from the clipboard, for whoever debugs the engine.
                if store.commandLine.isEmpty {
                    Text("No engine found")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                } else {
                    Label("Engine On The Mac", systemImage: "terminal")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .help(store.commandLine)
                        .contextMenu {
                            Button("Copy The Command") {
                                let pasteboard = NSPasteboard.general
                                pasteboard.clearContents()
                                pasteboard.setString(store.commandLine, forType: .string)
                            }
                        }
                }
                Spacer(minLength: 8)
                Text(generatedText)
                    .font(.system(size: 10))
                    .foregroundStyle(.secondary)
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 9)
            .background(.bar)
        }
    }

    private var generatedText: String {
        SeatCheckFreshness.overviewLine(checkedAt: monitor.lastRunAt, now: watch.now) ?? "\u{2014}"
    }

    private func verdictHelp(isCurrent: Bool) -> String {
        guard isCurrent else { return "Run a seat check to update this result." }
        return RunVerdict.meaning(phase: store.phase, verdict: store.summary?.overallVerdict) ?? ""
    }
}

/// The run's verdict:  a symbol and the words, in the tone's colour.  The words carry it.
struct RunVerdictLabel: View {
    let verdict: RunVerdict
    var font: Font = .title2.weight(.semibold)

    var body: some View {
        Label(verdict.words, systemImage: symbol)
            .font(font)
            .foregroundStyle(color)
    }

    private var symbol: String {
        switch verdict.tone {
        case .neutral: return "circle.dashed"
        case .pass: return "checkmark.circle.fill"
        case .fail: return "xmark.octagon.fill"
        case .notKnown: return "questionmark.circle.fill"
        }
    }

    private var color: Color {
        switch verdict.tone {
        case .neutral: return .secondary
        case .pass: return .green
        case .fail: return .red
        case .notKnown: return .orange
        }
    }
}

/// Condense diagnostics above the panel and keep the complete reason available to copy.
private struct SeatCheckDiagnostic: View {
    let title: String
    let reason: String
    var retry: (() -> Void)?

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            DisclosureGroup {
                Text(FailureReason.display(reason, lines: 3, characters: 450).text)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
                    .lineLimit(3)
                Button("Copy Full Reason") {
                    let pasteboard = NSPasteboard.general
                    pasteboard.clearContents()
                    pasteboard.setString(reason, forType: .string)
                }
                .buttonStyle(.link)
                .font(.caption)
            } label: {
                Label(title, systemImage: "exclamationmark.triangle")
                    .font(.callout.weight(.medium))
            }
            Spacer(minLength: 0)
            if let retry {
                Button("Retry Seat Check", systemImage: "arrow.clockwise", action: retry)
            }
        }
        .controlSize(.small)
        .padding(.horizontal, 18)
        .padding(.vertical, 6)
        .background(Color.orange.opacity(0.10))
    }
}

/// A detailed diagnostic for a panel that cannot load its own data.
struct FailureBanner: View {
    let reason: String
    var title: String = "The engine did not answer, so every cell reads unknown."

    var body: some View {
        let shown = FailureReason.display(reason)
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(.red)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.callout.weight(.medium))
                Text(shown.text)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                if shown.isShortened {
                    Button("Copy Full Reason") {
                        let pasteboard = NSPasteboard.general
                        pasteboard.clearContents()
                        pasteboard.setString(reason, forType: .string)
                    }
                    .buttonStyle(.link)
                    .font(.caption)
                    .help("Copies the whole reason, including the lines the banner leaves out.")
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 10)
        .background(Color.red.opacity(0.10))
    }
}

extension ThemeChoice {
    /// The scheme the window asks for;  nil leaves the system in charge.
    var colorScheme: ColorScheme? {
        switch self {
        case .system: return nil
        case .light: return .light
        case .dark: return .dark
        }
    }
}

/// The words behind a badge, as the row's help and VoiceOver value:  nothing is added to a
/// row that has none, so its own tooltip and VoiceOver reading stay as they were.
private struct BadgeWords: ViewModifier {
    let words: String?

    @ViewBuilder
    func body(content: Content) -> some View {
        if let words {
            content.help(words).accessibilityValue(Text(words))
        } else {
            content
        }
    }
}
