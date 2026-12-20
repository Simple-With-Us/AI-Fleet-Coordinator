import MusterKit
import Observation
import SwiftUI

@Observable final class WorkspacePreferences {
    private(set) var pins: Set<String>
    private var reviewed: [ReadingKey: ReadingRow] = [:]
    var filters: [PhoneDestination: String] = [:]
    private let defaults: UserDefaults
    private static let key = "MusterIOS.pinnedPanels"

    init(defaults: UserDefaults) {
        self.defaults = defaults
        pins = Set(defaults.stringArray(forKey: Self.key) ?? [])
    }

    func toggle(_ panel: PhoneDestination) {
        if !pins.insert(panel.id).inserted { pins.remove(panel.id) }
        defaults.set(pins.sorted(), forKey: Self.key)
    }

    func mark(_ key: ReadingKey, row: ReadingRow?) { reviewed[key] = row }

    func hasSeen(_ key: ReadingKey, row: ReadingRow) -> Bool { reviewed[key] == row }

    func clearSession() {
        reviewed.removeAll()
        filters.removeAll()
    }
}

@MainActor
struct ConnectionLine: View {
    let snapshot: CompanionSnapshot

    var body: some View {
        if snapshot.connection == .fixture {
            Label("Sample Data • No Live Connection", systemImage: "info.circle")
                .font(.footnote.weight(.medium))
                .foregroundStyle(MusterColor.metadata)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("connection.sample")
        } else {
            Label(snapshot.banner, systemImage: "info.circle")
                .font(.footnote).foregroundStyle(MusterColor.metadata)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

@MainActor
struct ReadingLink: View {
    let key: ReadingKey
    let row: ReadingRow
    let now: Date
    var showPanel = false

    var body: some View {
        RouteLink(route: .record(key)) {
            VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                if showPanel {
                    Label(key.panel.title, systemImage: key.panel.systemImage)
                        .font(.caption.weight(.medium)).foregroundStyle(MusterColor.metadata)
                }
                ReadingLine(title: row.title, detail: row.recovery?.explanation ?? row.detail,
                            state: row.displayState(at: now), source: row.source)
                if let stamp = row.observation {
                    Timestamp(stamp: stamp, now: now)
                }
            }
            .padding(.vertical, MusterSpacing.xSmall)
            .accessibilityElement(children: .combine)
        }
        .accessibilityIdentifier(row.id == "unit-status" ? "reading.serverStatus.unit-status" : "reading.\(key.panel.id)")
    }
}

@MainActor
struct Timestamp: View {
    let stamp: ObservationStamp
    let now: Date

    var body: some View {
        HStack(spacing: MusterSpacing.xSmall) {
            if !stamp.isCurrent(at: now) { Text("Last Known").fontWeight(.semibold) }
            Text(stamp.collectedAt.formatted(.relative(presentation: .named, unitsStyle: .abbreviated)))
        }
        .font(.caption.monospacedDigit()).foregroundStyle(MusterColor.metadata)
        .accessibilityElement(children: .combine)
    }
}

@MainActor
struct OverviewScreen: View {
    let store: CompanionStore
    @Environment(WorkspacePreferences.self) private var preferences
    @Environment(\.dynamicTypeSize) private var textSize
    @Environment(\.scenePhase) private var scenePhase
    @State private var includeReviewed = false
    @State private var scrollingIssues: [AttentionItem]?
    /// The last open-alert queue this screen built, so a body pass that changes nothing
    /// about the snapshot or the clock does not walk every panel again.
    @State private var incidentMemo = DerivationMemo<IncidentKey, [AttentionItem]>()

    private struct IncidentKey: Equatable {
        let snapshotRevision: Int
        let date: Date
    }

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { tick in
            let snapshot = store.snapshot
            // Hold the list during a gesture. Tapping still resolves the stable key
            // against the latest snapshot, including when a reading disappeared.
            let issues = (snapshot.connection == .reported ? scrollingIssues : nil)
                ?? incidentMemo.value(for: IncidentKey(snapshotRevision: store.snapshotRevision, date: tick.date)) {
                    snapshot.incidents(at: tick.date)
                }
            let remaining = issues.filter { !preferences.hasSeen(ReadingKey($0.destination, $0.row.id), row: $0.row) }
            List {
                Section {
                    ReceiptStorageNotice(store: store)
                    RefreshNotice(store: store)
                    if snapshot.connection == .disconnected {
                        ContentUnavailableView("No Paired Host", systemImage: "desktopcomputer.trianglebadge.exclamationmark",
                            description: Text("Connect a trusted host to see fleet readings."))
                        firstRunExplanation
                        RouteLink(route: .settings) { Label("Connection Settings", systemImage: "gearshape") }
                    } else {
                        hero(snapshot, issues: issues)
                        host(.services, label: "Mac", symbol: "desktopcomputer", card: snapshot.mac, now: tick.date)
                        host(.serverStatus, label: "Server", symbol: "server.rack", card: snapshot.server, now: tick.date)
                    }
                }
                followUps
                if issues.isEmpty, let change = snapshot.history.first {
                    Section {
                        RouteLink(route: .panel(.actionHistory)) {
                            ReadingLine(title: change.title, detail: change.detail, state: change.state, source: change.when)
                        }
                    } header: {
                        MusterSectionHeader("Last Reported Action")
                    }
                }
                pins(snapshot, at: tick.date)
                if !issues.isEmpty {
                    Section {
                        if remaining.count != issues.count {
                            Toggle("Include Reviewed (\(issues.count - remaining.count))", isOn: $includeReviewed)
                                .monospacedDigit()
                        }
                        ForEach(includeReviewed ? issues : remaining) { item in
                            let key = ReadingKey(item.destination, item.row.id)
                            let reviewed = preferences.hasSeen(key, row: item.row)
                            ReadingLink(key: key, row: item.row, now: tick.date, showPanel: true)
                                .swipeActions(allowsFullSwipe: false) {
                                    Button(reviewed ? "Mark Unread" : "Reviewed") {
                                        preferences.mark(key, row: reviewed ? nil : item.row)
                                    }.tint(.indigo)
                                }
                        }
                        if !includeReviewed && remaining.isEmpty {
                            Text("All alerts reviewed.  Their conditions are still open.").foregroundStyle(MusterColor.metadata)
                        }
                    } header: {
                        MusterSectionHeader("Needs Review • \(remaining.count)").monospacedDigit()
                    } footer: {
                        Text("Reviewing an alert hides this reading until it changes or you disconnect.")
                    }
                }
                if snapshot.connection != .disconnected {
                    if !snapshot.overviewOffers.isEmpty {
                        Section {
                            ForEach(snapshot.overviewOffers) { offer in
                                Button(offer.title) { Task { await store.begin(offer) } }
                                    .disabled(store.receiptStorageWarning != nil)
                            }
                        } header: {
                            MusterSectionHeader("Check Again")
                        }
                    }
                }
                Section {
                    RouteLink(route: .settings) { Label("Settings", systemImage: "gearshape") }
                }
            }
            .accessibilityIdentifier("overview.list")
            .refreshable { await store.refreshNow(.cheap) }
            .onScrollPhaseChange { _, phase in
                if phase == .idle {
                    scrollingIssues = nil
                } else if scrollingIssues == nil && snapshot.connection == .reported {
                    scrollingIssues = issues
                }
            }
        }
        .navigationTitle("Overview")
        .navigationBarTitleDisplayMode(.inline)
        .onChange(of: store.snapshot.connection) { _, _ in
            scrollingIssues = nil
            includeReviewed = false
        }
        .onChange(of: scenePhase) { _, phase in
            if phase != .active { scrollingIssues = nil }
        }
        .onDisappear { scrollingIssues = nil }
    }

    /// What a first run is waiting for, what stays on the Mac, and what pairing will
    /// allow.  It explains the wait without offering a pairing flow this build cannot run.
    private var firstRunExplanation: some View {
        MusterCard {
            VStack(alignment: .leading, spacing: MusterSpacing.small) {
                Text("Waiting For A Paired Mac").font(.headline)
                Text("Muster shows readings from a Mac you pair through the live bridge.\u{00A0} The bridge stays off until the owner approves it, so this build cannot pair yet.")
                    .font(.subheadline)
                    .fixedSize(horizontal: false, vertical: true)
                Text("Stays On The Mac").font(.subheadline.weight(.semibold))
                Text("Folders, Keep Services Running, and Check For Updates stay on the Mac.")
                    .font(.subheadline)
                    .fixedSize(horizontal: false, vertical: true)
                Text("Once A Mac Is Paired").font(.subheadline.weight(.semibold))
                Text("The phone will show readings, alerts and action receipts, and can ask for the actions the Mac allows.")
                    .font(.subheadline)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .accessibilityIdentifier("overview.firstRun")
    }

    /// The fleet verdict, the open-alert count and the connection line, on one card.
    /// The count badge sizes itself to its number, and the two sides stack at
    /// accessibility sizes so the banner keeps the full width instead of truncating.
    @ViewBuilder private func hero(_ snapshot: CompanionSnapshot, issues: [AttentionItem]) -> some View {
        let badge = Text("\(issues.count)")
            .font(.largeTitle.bold())
            .monospacedDigit()
            .foregroundStyle(issues.isEmpty ? MusterColor.metadata : Color.primary)
            .padding(.horizontal, MusterSpacing.small)
            .padding(.vertical, MusterSpacing.xSmall)
            .background(issues.isEmpty ? Color.secondary.opacity(0.14) : Color.orange.opacity(0.14),
                        in: RoundedRectangle(cornerRadius: MusterRadius.control, style: .continuous))
        let status = VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
            if hasText(snapshot.verdict) {
                StatusPill(style: verdictStyle(snapshot))
            }
            if snapshot.connection == .reported && snapshot.units.isEmpty {
                Text("Awaiting server status").font(.subheadline)
            }
            ConnectionLine(snapshot: snapshot)
            if showsRefreshedNote(snapshot) {
                Text(snapshot.refreshedNote)
                    .font(.caption)
                    .foregroundStyle(MusterColor.metadata)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        MusterCard {
            if textSize.isAccessibilitySize {
                VStack(alignment: .leading, spacing: MusterSpacing.small) {
                    badge
                    status
                }
            } else {
                HStack(alignment: .firstTextBaseline, spacing: MusterSpacing.medium) {
                    badge
                    status
                }
            }
        }
        .listRowBackground(MusterColor.groupedBackground)
        .listRowInsets(EdgeInsets(top: MusterSpacing.xSmall, leading: MusterSpacing.large,
                                  bottom: MusterSpacing.xSmall, trailing: MusterSpacing.large))
        .listRowSeparator(.hidden)
    }

    /// The fleet verdict as the card's status.  The tone follows the two place
    /// states, so the word and the tint can never disagree about the fleet, and a
    /// snapshot that holds no verdict stays neutral instead of claiming a healthy
    /// fleet.  The symbol carries the same meaning as the tint, never the tint alone.
    private func verdictStyle(_ snapshot: CompanionSnapshot) -> MusterStatusStyle {
        if snapshot.verdict == "No Fleet Verdict" {
            return MusterStatusStyle(tone: .neutral, symbol: "questionmark.circle", title: snapshot.verdict)
        }
        let states = [snapshot.mac.state, snapshot.server.state]
        if states.contains(.attention) {
            return MusterStatusStyle(tone: .attention, symbol: "exclamationmark.circle", title: snapshot.verdict)
        }
        if states.contains(.unavailable) {
            return MusterStatusStyle(tone: .neutral, symbol: "minus.circle", title: snapshot.verdict)
        }
        return MusterStatusStyle(tone: .healthy, symbol: "checkmark.circle", title: snapshot.verdict)
    }

    /// The report note, shown only when it says something the connection line does not.
    private func showsRefreshedNote(_ snapshot: CompanionSnapshot) -> Bool {
        hasText(snapshot.refreshedNote) && snapshot.refreshedNote != snapshot.banner
    }

    /// Whether a snapshot string holds anything to read, without trimming it.
    private func hasText(_ text: String) -> Bool {
        text.contains(where: { !$0.isWhitespace })
    }

    @ViewBuilder private var followUps: some View {
        let pending = store.receipts.filter { $0.isPending || store.needsFollowUp($0) }
        if !pending.isEmpty {
            Section {
                ForEach(pending) { receipt in
                    RouteLink(route: .receipt(receipt.id)) {
                        Label {
                            VStack(alignment: .leading) {
                                Text(receipt.title)
                                Text(store.needsFollowUp(receipt) ? store.unitCheckLabel(receipt) : receipt.statusLabel)
                                    .font(.subheadline).foregroundStyle(MusterColor.metadata)
                            }
                        } icon: { Image(systemName: "clock") }
                    }
                }
            } header: {
                MusterSectionHeader("Waiting for Confirmation")
            }
        }
        let observed = store.receipts.filter { receipt in
            guard let observation = receipt.observation, observation.state == .running else { return false }
            return store.snapshot.units.contains {
                $0.id == observation.subjectID && $0.observation?.generation == observation.generation
                    && $0.displayState(at: Date()) == .healthy
            }
        }
        if !observed.isEmpty {
            Section {
                ForEach(observed) { receipt in
                    RouteLink(route: .receipt(receipt.id)) {
                        Label(receipt.title, systemImage: "checkmark.circle")
                    }
                }
            } header: {
                MusterSectionHeader("Recovered")
            }
        }
    }

    @ViewBuilder private func pins(_ snapshot: CompanionSnapshot, at now: Date) -> some View {
        let panels = PhoneDestination.allCases.filter { preferences.pins.contains($0.id) }
        if !panels.isEmpty {
            Section {
                ForEach(panels) { panel in PanelLink(snapshot: snapshot, panel: panel, now: now) }
            } header: {
                MusterSectionHeader("Pinned")
            }
        }
    }

    private func host(_ panel: PhoneDestination, label: String, symbol: String, card: PlaceCard, now: Date) -> some View {
        let rows = panel == .services ? store.snapshot.services + store.snapshot.agents : store.snapshot.units
        let oldest = rows.compactMap(\.observation).min { $0.collectedAt < $1.collectedAt }
        let affected = rows.filter { $0.displayState(at: now) != .healthy }.count
        return RouteLink(route: .panel(panel)) {
            let icon = Image(systemName: symbol)
                .resizable().scaledToFit()
                .frame(width: 26, height: 24)
                .foregroundStyle(.tint).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                Group {
                    if textSize.isAccessibilitySize {
                        VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                            HStack(spacing: MusterSpacing.medium) {
                                icon
                                Text(label).font(.headline)
                            }
                            // Keep the entire row width for the count and age at large sizes.
                            hostStatus(affected, total: rows.count, oldest: oldest, now: now)
                        }
                    } else {
                        HStack(spacing: MusterSpacing.medium) {
                            icon
                            Text(label).font(.headline).layoutPriority(1)
                            Spacer(minLength: 0)
                            hostStatus(affected, total: rows.count, oldest: oldest, now: now)
                        }
                    }
                }
                // The place card's own words, so the row says what the Mac's card says.
                placeLine(card)
            }
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityElement(children: .combine)
        }
        .accessibilityIdentifier("overview.host.\(panel.id)")
    }

    /// The place card's line and source under the host row, in the Mac's words.  A place
    /// that is not healthy says so with a symbol beside its text, so the state never
    /// rests on the tint alone, and every size wraps the line instead of cutting it.
    @ViewBuilder private func placeLine(_ card: PlaceCard) -> some View {
        let text = [card.line, card.source].filter { !$0.isEmpty }.joined(separator: " \u{00B7} ")
        if hasText(text) {
            if card.state == .healthy {
                Text(text)
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(MusterColor.metadata)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                Label {
                    Text(text)
                } icon: {
                    Image(systemName: card.state.systemImage)
                        .foregroundStyle(MusterStatusStyle(card.state).tone.legible)
                        .accessibilityHidden(true)
                }
                .font(.caption.monospacedDigit())
                .foregroundStyle(MusterColor.metadata)
                .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func hostStatus(_ affected: Int, total: Int, oldest: ObservationStamp?, now: Date) -> some View {
        VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
            Text(total == 0 ? "No readings" : affected == 0 ? "No alerts" : "\(affected) of \(total) flagged")
                .font(.subheadline.weight(.medium))
                .monospacedDigit()
            if let oldest {
                Text("Oldest • \(oldest.collectedAt.formatted(.relative(presentation: .named, unitsStyle: .abbreviated)))")
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(oldest.isCurrent(at: now) ? MusterColor.metadata : Color.primary)
            }
        }
    }
}

@MainActor
private struct PanelLink: View {
    let snapshot: CompanionSnapshot
    let panel: PhoneDestination
    let now: Date

    var body: some View {
        let rows = snapshot.rows(for: panel)
        let count = rows.filter { $0.displayState(at: now) != .healthy }.count
        let worst = rows.map { $0.displayState(at: now) }.max { $0.severityRank < $1.severityRank }
        RouteLink(route: .panel(panel)) {
            Label {
                VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                    Text(panel.title)
                    if let worst, count > 0 {
                        Label("\(worst.title) • \(count)", systemImage: worst.systemImage)
                            .font(.caption.monospacedDigit()).foregroundStyle(MusterColor.metadata)
                    } else if rows.isEmpty {
                        Text("No readings").font(.caption).foregroundStyle(MusterColor.metadata)
                    }
                }
            } icon: { Image(systemName: panel.systemImage).foregroundStyle(.tint) }
            .frame(minHeight: 44)
        }
        .accessibilityIdentifier("panel.\(panel.id)")
    }
}

@MainActor
struct FleetScreen: View {
    let store: CompanionStore
    @State private var panelQuery = ""

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { tick in
            // One search field over The Mac, The Server and The Fleet, ranked the way
            // Quick Open ranks it on the Mac.
            let matches = PanelSearch.panels(matching: panelQuery)
            List {
                ConnectionLine(snapshot: store.snapshot)
                RefreshNotice(store: store)
                if matches.isEmpty {
                    ContentUnavailableView.search(text: panelQuery)
                }
                ForEach([PhoneTab.mac, .server, .fleet]) { group in
                    let panels = matches.filter { $0.tab == group }
                    if !panels.isEmpty {
                        Section {
                            ForEach(panels) { panel in
                                PanelLink(snapshot: store.snapshot, panel: panel, now: tick.date)
                            }
                        } header: {
                            MusterSectionHeader(group.title)
                        }
                    }
                }
                RouteLink(route: .settings) { Label("Settings", systemImage: "gearshape") }
            }
            .accessibilityIdentifier("fleet.list")
            .refreshable { await store.refreshNow(.cheap) }
        }
        .navigationTitle("Fleet")
        .navigationBarTitleDisplayMode(.inline)
        .searchable(text: $panelQuery, placement: .navigationBarDrawer(displayMode: .always),
                    prompt: "Find a panel")
    }
}

@MainActor
struct SearchScreen: View {
    let store: CompanionStore
    @Binding var query: String
    @FocusState private var searching: Bool
    /// The query the results were built from.  It follows the field after a short pause,
    /// so a keystroke does not scan every panel of a large report.
    @State private var settledQuery = ""

    var body: some View {
        let index = store.searchIndex
        let matches = index.search(settledQuery)
        let receipts = store.receipts.filter { !$0.id.isEmpty && !settledQuery.isEmpty &&
            [$0.title, $0.id, $0.statusLabel].joined(separator: " ").localizedCaseInsensitiveContains(settledQuery) }
        // One clock for the whole list: every row's age follows it, and no row carries a
        // timeline of its own.
        TimelineView(.periodic(from: .now, by: 30)) { tick in
            List {
                if matches.isEmpty && receipts.isEmpty {
                    ContentUnavailableView.search(text: settledQuery)
                }
                if !receipts.isEmpty {
                    Section {
                        ForEach(receipts) { receipt in
                            RouteLink(route: .receipt(receipt.id)) { Label(receipt.title, systemImage: "clock") }
                        }
                    } header: {
                        MusterSectionHeader("Activity")
                    }
                }
                if !matches.isEmpty {
                    Section {
                        ForEach(matches) { match in
                            if let id = match.rowID, let row = index.row(for: ReadingKey(match.panel, id)) {
                                ReadingLink(key: ReadingKey(match.panel, id), row: row, now: tick.date, showPanel: true)
                            } else {
                                RouteLink(route: .panel(match.panel)) {
                                    Label(match.panel.title, systemImage: match.panel.systemImage)
                                }
                            }
                        }
                    } header: {
                        MusterSectionHeader(settledQuery.isEmpty ? "Browse All Panels" : "Readings And Panels")
                    }
                }
            }
        }
        .navigationTitle("Search")
        .navigationBarTitleDisplayMode(.inline)
        .searchable(text: $query, placement: .navigationBarDrawer(displayMode: .always),
                    prompt: "Seat, service, action or receipt")
        .searchFocused($searching)
        .onAppear { searching = true }
        .autocorrectionDisabled()
        .textInputAutocapitalization(.never)
        .task(id: query) {
            // A short pause lets a fast typist's keystrokes land before the scan runs.
            try? await Task.sleep(nanoseconds: 200_000_000)
            guard !Task.isCancelled else { return }
            settledQuery = query
        }
    }
}
