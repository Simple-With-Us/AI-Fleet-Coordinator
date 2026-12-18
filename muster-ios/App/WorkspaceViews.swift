import MusterKit
import Observation
import SwiftUI

@Observable final class WorkspacePreferences {
    private(set) var pins: Set<String>
    private var reviewed: [ReadingKey: ReadingRow] = [:]
    var filters: [PhoneDestination: String] = [:]
    private static let key = "MusterIOS.pinnedPanels"

    init() {
        pins = Set(UserDefaults.standard.stringArray(forKey: Self.key) ?? [])
    }

    func toggle(_ panel: PhoneDestination) {
        if !pins.insert(panel.id).inserted { pins.remove(panel.id) }
        UserDefaults.standard.set(pins.sorted(), forKey: Self.key)
    }

    func mark(_ key: ReadingKey, row: ReadingRow?) { reviewed[key] = row }

    func hasSeen(_ key: ReadingKey, row: ReadingRow) -> Bool { reviewed[key] == row }

    func clearSession() {
        reviewed.removeAll()
        filters.removeAll()
    }
}

struct ConnectionLine: View {
    let snapshot: CompanionSnapshot

    var body: some View {
        Label(snapshot.banner, systemImage: snapshot.connection == .fixture ? "testtube.2" : "info.circle")
            .font(.footnote).foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)
    }
}

struct ReadingLink: View {
    let key: ReadingKey
    let row: ReadingRow
    let now: Date
    var showPanel = false

    var body: some View {
        RouteLink(route: .record(key)) {
            VStack(alignment: .leading, spacing: 3) {
                if showPanel {
                    Label(key.panel.title, systemImage: key.panel.systemImage)
                        .font(.caption.weight(.medium)).foregroundStyle(.secondary)
                }
                ReadingLine(title: row.title, detail: row.recovery?.explanation ?? row.detail,
                            state: row.displayState(at: now), source: row.source)
                if let stamp = row.observation {
                    Timestamp(stamp: stamp, now: now)
                }
            }
            .padding(.vertical, 4)
            .accessibilityElement(children: .combine)
        }
        .accessibilityIdentifier(row.id == "unit-status" ? "reading.serverStatus.unit-status" : "reading.\(key.panel.id)")
    }
}

struct Timestamp: View {
    let stamp: ObservationStamp
    let now: Date

    var body: some View {
        HStack(spacing: 4) {
            if !stamp.isCurrent(at: now) { Text("Last Known").fontWeight(.semibold) }
            Text(stamp.collectedAt, style: .relative)
            Text(stamp.collectedAt > now ? "ahead" : "ago")
        }
        .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
        .accessibilityElement(children: .combine)
    }
}

struct OverviewScreen: View {
    let store: CompanionStore
    @Environment(WorkspacePreferences.self) private var preferences
    @State private var includeReviewed = false

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { tick in
            let snapshot = store.snapshot
            let issues = snapshot.incidents(at: tick.date)
            let remaining = issues.filter { !preferences.hasSeen(ReadingKey($0.destination, $0.row.id), row: $0.row) }
            List {
                Section {
                    ConnectionLine(snapshot: snapshot)
                    ReceiptStorageNotice(store: store)
                    if snapshot.connection == .disconnected {
                        ContentUnavailableView("No Paired Host", systemImage: "desktopcomputer.trianglebadge.exclamationmark",
                            description: Text("Connect a trusted host to see fleet readings."))
                        RouteLink(route: .settings) { Label("Connection Settings", systemImage: "gearshape") }
                    } else {
                        HStack(alignment: .firstTextBaseline, spacing: 12) {
                            Text("\(issues.count)").font(.largeTitle.bold()).monospacedDigit()
                                .foregroundStyle(issues.isEmpty ? Color.secondary : Color.primary)
                            VStack(alignment: .leading) {
                                Text(issues.isEmpty ? "No Open Alerts" : "Needs Attention").font(.headline)
                                if snapshot.connection == .reported && snapshot.units.isEmpty {
                                    Text("Awaiting server status").font(.subheadline)
                                }
                                Text(snapshot.refreshedNote).font(.caption).foregroundStyle(.secondary)
                            }
                        }
                        .accessibilityElement(children: .combine)
                    }
                }
                followUps
                pins(snapshot, at: tick.date)
                if snapshot.connection != .disconnected {
                    Section("Hosts") {
                        host(.services, label: "Mac", symbol: "desktopcomputer", now: tick.date)
                        host(.serverStatus, label: "Server", symbol: "server.rack", now: tick.date)
                    }
                }
                if !issues.isEmpty {
                    Section {
                        if remaining.count != issues.count {
                            Toggle("Include Reviewed (\(issues.count - remaining.count))", isOn: $includeReviewed)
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
                            Text("All alerts reviewed.  Their conditions are still open.").foregroundStyle(.secondary)
                        }
                    } header: {
                        Text("Needs Review • \(remaining.count)")
                    } footer: {
                        Text("Reviewing an alert hides this reading until it changes or you disconnect.")
                    }
                }
                if snapshot.connection != .disconnected {
                    if !snapshot.overviewOffers.isEmpty {
                        Section("Check Again") {
                            ForEach(snapshot.overviewOffers) { offer in
                                Button(offer.title) { store.begin(offer) }
                                    .disabled(store.receiptStorageWarning != nil)
                            }
                        }
                    }
                }
                Section {
                    RouteLink(route: .settings) { Label("Settings", systemImage: "gearshape") }
                }
            }
            .accessibilityIdentifier("overview.list")
        }
        .navigationTitle("Overview")
    }

    @ViewBuilder private var followUps: some View {
        let pending = store.receipts.filter { $0.isPending || store.needsFollowUp($0) }
        if !pending.isEmpty {
            Section("Waiting for Confirmation") {
                ForEach(pending) { receipt in
                    RouteLink(route: .receipt(receipt.id)) {
                        Label {
                            VStack(alignment: .leading) {
                                Text(receipt.title)
                                Text(store.needsFollowUp(receipt) ? store.unitCheckLabel(receipt) : receipt.statusLabel)
                                    .font(.subheadline).foregroundStyle(.secondary)
                            }
                        } icon: { Image(systemName: "clock") }
                    }
                }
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
            Section("Recovered") {
                ForEach(observed) { receipt in
                    RouteLink(route: .receipt(receipt.id)) {
                        Label(receipt.title, systemImage: "checkmark.circle")
                    }
                }
            }
        }
    }

    @ViewBuilder private func pins(_ snapshot: CompanionSnapshot, at now: Date) -> some View {
        let panels = PhoneDestination.allCases.filter { preferences.pins.contains($0.id) }
        if !panels.isEmpty {
            Section("Pinned") {
                ForEach(panels) { panel in PanelLink(snapshot: snapshot, panel: panel, now: now) }
            }
        }
    }

    private func host(_ panel: PhoneDestination, label: String, symbol: String, now: Date) -> some View {
        let rows = panel == .services ? store.snapshot.services + store.snapshot.agents : store.snapshot.units
        let oldest = rows.compactMap(\.observation).min { $0.collectedAt < $1.collectedAt }
        let affected = rows.filter { $0.displayState(at: now) != .healthy }.count
        return RouteLink(route: .panel(panel)) {
            Label {
                VStack(alignment: .leading, spacing: 4) {
                    Text(label).font(.headline)
                    Text(rows.isEmpty ? "No readings" : "\(affected) of \(rows.count) need attention")
                        .font(.subheadline)
                    if let oldest {
                        Text("Oldest reading").font(.caption).foregroundStyle(.secondary)
                        Timestamp(stamp: oldest, now: now)
                    }
                }
            } icon: { Image(systemName: symbol) }
        }
    }
}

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
                VStack(alignment: .leading, spacing: 4) {
                    Text(panel.title)
                    if let worst, count > 0 {
                        Label("\(worst.title) • \(count)", systemImage: worst.systemImage)
                            .font(.caption).foregroundStyle(.secondary)
                    } else if rows.isEmpty {
                        Text("No readings").font(.caption).foregroundStyle(.secondary)
                    }
                }
            } icon: { Image(systemName: panel.systemImage).foregroundStyle(.tint) }
            .frame(minHeight: 44)
        }
        .accessibilityIdentifier("panel.\(panel.id)")
    }
}

struct FleetScreen: View {
    let store: CompanionStore

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { tick in
            List {
                ConnectionLine(snapshot: store.snapshot)
                ForEach([PhoneTab.mac, .server, .fleet]) { group in
                    Section(group.title) {
                        ForEach(PhoneDestination.listed(in: group)) { panel in
                            PanelLink(snapshot: store.snapshot, panel: panel, now: tick.date)
                        }
                    }
                }
                RouteLink(route: .settings) { Label("Settings", systemImage: "gearshape") }
            }
            .accessibilityIdentifier("fleet.list")
        }
        .navigationTitle("Fleet")
    }
}

struct SearchScreen: View {
    let store: CompanionStore
    @Binding var query: String
    @FocusState private var searching: Bool

    var body: some View {
        let matches = store.snapshot.search(query)
        let receipts = store.receipts.filter { !$0.id.isEmpty && !query.isEmpty &&
            [$0.title, $0.id, $0.statusLabel].joined(separator: " ").localizedCaseInsensitiveContains(query) }
        List {
            if matches.isEmpty && receipts.isEmpty {
                ContentUnavailableView.search(text: query)
            }
            if !receipts.isEmpty {
                Section("Activity") {
                    ForEach(receipts) { receipt in
                        RouteLink(route: .receipt(receipt.id)) { Label(receipt.title, systemImage: "clock") }
                    }
                }
            }
            if !matches.isEmpty {
                Section(query.isEmpty ? "Browse All Panels" : "Readings and Panels") {
                    ForEach(matches) { match in
                        if let id = match.rowID,
                           let row = store.snapshot.reading(ReadingKey(match.panel, id)) {
                            TimelineView(.periodic(from: .now, by: 30)) { tick in
                                ReadingLink(key: ReadingKey(match.panel, id), row: row, now: tick.date, showPanel: true)
                            }
                        } else {
                            RouteLink(route: .panel(match.panel)) {
                                Label(match.panel.title, systemImage: match.panel.systemImage)
                            }
                        }
                    }
                }
            }
        }
        .navigationTitle("Search")
        .searchable(text: $query, placement: .navigationBarDrawer(displayMode: .always),
                    prompt: "Seat, service, action or receipt")
        .searchFocused($searching)
        .onAppear { searching = true }
        .autocorrectionDisabled()
        .textInputAutocapitalization(.never)
    }
}
