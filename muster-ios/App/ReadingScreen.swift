import MusterKit
import SwiftUI

struct PanelScreen: View {
    let store: CompanionStore
    let destination: PhoneDestination
    @Environment(WorkspacePreferences.self) private var preferences

    private var query: Binding<String> {
        Binding(get: { preferences.filters[destination] ?? "" }, set: { preferences.filters[destination] = $0 })
    }

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { tick in
            let presentation = store.presentation(for: destination, at: tick.date)
            // One pass over the panel's rows answers the filter, the lookup and the order.
            let visible = presentation.index.matching(query.wrappedValue)
            List {
                ConnectionLine(snapshot: store.snapshot)
                RefreshNotice(store: store)
                // The empty view below already carries the empty message.
                if let banner = presentation.banner, presentation.state != .empty {
                    PanelBanner(state: presentation.state, text: banner)
                }
                evidenceLinks
                if presentation.rows.isEmpty {
                    ContentUnavailableView("No Readings", systemImage: destination.systemImage,
                        description: Text(store.snapshot.connection == .disconnected
                            ? "No host is connected." : "This source has not reported any readings."))
                } else if visible.isEmpty {
                    ContentUnavailableView.search(text: query.wrappedValue)
                } else {
                    Section(destination.sourceLine) {
                        ForEach(visible) { row in
                            ReadingLink(key: ReadingKey(destination, row.id), row: row, now: tick.date)
                        }
                    }
                }
            }
            .refreshable { await store.refreshNow(destination.refreshKind) }
        }
        .searchable(text: query, prompt: "Filter \(destination.title)")
        .navigationTitle(destination.title)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            let pinned = preferences.pins.contains(destination.id)
            Button {
                preferences.toggle(destination)
            } label: {
                Label(pinned ? "Unpin From Overview" : "Pin to Overview", systemImage: pinned ? "pin.fill" : "pin")
            }
            .accessibilityLabel(pinned ? "Unpin From Overview" : "Pin to Overview")
        }
    }

    @ViewBuilder private var evidenceLinks: some View {
        if [.complianceGrid, .seatDetail, .driftHistory, .seats].contains(destination) {
            let inventory = store.snapshot.showsInventoryOnly
            Section(inventory ? "Server Inventory" : "Evidence") {
                RouteLink(route: .checks(seat: nil, rule: nil, compare: false, drift: !inventory && destination == .driftHistory)) {
                    if inventory {
                        Label("Browse Inventory", systemImage: "shippingbox")
                    } else {
                        Label(destination == .driftHistory ? "Review Drift" : "Browse Checks", systemImage: "checklist")
                    }
                }
                RouteLink(route: .checks(seat: nil, rule: nil, compare: true, drift: false)) {
                    Label("Compare Seats", systemImage: "rectangle.split.2x1")
                }
                .accessibilityIdentifier("seats.compare")
            }
        }
    }
}

struct ReadingScreen: View {
    let store: CompanionStore
    let key: ReadingKey
    @State private var weight = "150"
    @State private var interval = 30
    @Environment(WorkspacePreferences.self) private var preferences

    var body: some View {
        TimelineView(.periodic(from: .now, by: 15)) { tick in
            if let row = store.snapshot.reading(key) {
                List {
                    ConnectionLine(snapshot: store.snapshot)
                    subject(row, at: tick.date)
                    ReceiptStorageNotice(store: store)
                    if row.id == "knob-theme" && store.snapshot.connection == .fixture {
                        Section("Preview on This Device") {
                            Stepper("Interval • \(interval) minutes", value: $interval, in: 5...60, step: 5)
                            Button("Preview Default") { interval = 30 }
                            Text("The Mac will need to check the current value again before applying an edit.")
                                .font(.footnote).foregroundStyle(.secondary)
                        }
                    }
                    actions(row, at: tick.date)
                    if !row.evidence.isEmpty {
                        Section("Evidence") {
                            ForEach(row.evidence.indices, id: \.self) { index in
                                let field = row.evidence[index]
                                LabeledContent(field.label, value: field.value)
                            }
                        }
                    }
                    links(row, at: tick.date)
                }
                .accessibilityIdentifier("reading.list")
            } else {
                ContentUnavailableView("Reading No Longer Available", systemImage: "rectangle.slash",
                    description: Text("Return to the list to see the latest report."))
            }
        }
        .navigationTitle(key.panel.title)
        .navigationBarTitleDisplayMode(.inline)
    }

    @ViewBuilder private func subject(_ item: ReadingRow, at now: Date) -> some View {
        let row = visibleRow(item, at: now)
        let seen = preferences.hasSeen(key, row: row)
        Section {
            Text(row.title).font(.title2.bold()).accessibilityAddTraits(.isHeader)
            StatusLabel(state: row.state)
            if let recovery = row.recovery {
                Label(recovery.explanation, systemImage: "info.circle")
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(recovery.explanation)
                    .accessibilityIdentifier("report.recovery")
            }
            Text(row.detail)
            Text(row.source).font(.subheadline).foregroundStyle(.secondary)
            if let stamp = row.observation {
                Timestamp(stamp: stamp, now: now)
                DisclosureGroup("Report Details") {
                    LabeledContent("Generation", value: stamp.generation)
                    LabeledContent("Valid For", value: "\((stamp.validFor / 60).formatted()) minutes")
                }
            }
            if row.state != .healthy {
                Button(seen ? "Mark Unread" : "Mark Reviewed") {
                    preferences.mark(key, row: seen ? nil : row)
                }
                .frame(minHeight: 44)
            }
        }
    }

    private func visibleRow(_ row: ReadingRow, at now: Date) -> ReadingRow {
        var visible = row
        visible.state = row.displayState(at: now)
        return visible
    }

    @ViewBuilder private func actions(_ row: ReadingRow, at now: Date) -> some View {
        let receipts = store.receipts.filter { receipt in row.controls.contains { $0.id == receipt.offerID } }
        if !receipts.isEmpty {
            Section("Recent Activity") {
                ForEach(receipts.prefix(3)) { receipt in
                    RouteLink(route: .receipt(receipt.id)) {
                        VStack(alignment: .leading) {
                            Text(receipt.title)
                            Text(store.needsFollowUp(receipt) ? store.unitCheckLabel(receipt) : receipt.statusLabel)
                                .font(.subheadline).foregroundStyle(.secondary)
                        }
                    }
                }
            }
        }
        if !row.controls.isEmpty {
            Section("Actions") {
                ForEach(row.controls) { offer in
                    if case .notRemote(let reason) = offer.kind {
                        VStack(alignment: .leading, spacing: 6) {
                            Label(offer.title, systemImage: "lock")
                            Text(reason).font(.footnote).foregroundStyle(.secondary)
                        }
                        .accessibilityElement(children: .combine)
                    } else if let pending = receipts.first(where: {
                        $0.offerID == offer.id && ($0.isPending || store.needsFollowUp($0))
                    }) {
                        RouteLink(route: .receipt(pending.id)) { Label("Check Original Request", systemImage: "clock") }
                    } else if row.mayOffer(offer, at: now) && relevant(offer) && store.snapshot.connection == .fixture {
                        if offer.id == "resource/cpu-weight" {
                            let proposed = Int(weight)
                            TextField("New CPU Weight", text: $weight)
                                .keyboardType(.numberPad)
                            Button("Review CPU Weight") { store.begin(offer, cpuWeight: proposed) }
                                .disabled(store.receiptStorageWarning != nil || !(1...10_000).contains(proposed ?? 0)
                                    || row.detail == "Fixture value \(proposed ?? 0)")
                            Text("Use 1 through 10,000.  Higher weights give busy workers a larger CPU share.")
                                .font(.footnote).foregroundStyle(.secondary)
                        } else {
                            OfferButton(offer: offer) { store.begin(offer) }
                                .disabled(store.receiptStorageWarning != nil)
                        }
                    } else if relevant(offer) {
                        VStack(alignment: .leading) {
                            Label(offer.title, systemImage: "lock")
                            Text("A current, authorized reading is required.").font(.footnote).foregroundStyle(.secondary)
                        }
                    }
                }
            }
        }
    }

    private func relevant(_ offer: ControlOffer) -> Bool {
        switch offer.id {
        case "unit/unit-status/restart": return store.snapshot.reading(key)?.recovery != nil
        case "listener/resume": return store.snapshot.operatorPaused
        case "listener/pause-wakes": return !store.snapshot.operatorPaused
        default: return true
        }
    }

    @ViewBuilder private func links(_ row: ReadingRow, at now: Date) -> some View {
        if let seat = row.seatID {
            Section("Seat Evidence") {
                RouteLink(route: .checks(seat: seat, rule: row.ruleID, compare: false, drift: key.panel == .driftHistory)) {
                    if store.snapshot.showsInventoryOnly {
                        Label(row.ruleID == nil ? "Review Inventory" : "Review This Item", systemImage: "shippingbox")
                    } else {
                        Label(row.ruleID == nil ? "Review Checks" : "Review This Rule", systemImage: "checklist")
                    }
                }
                RouteLink(route: .checks(seat: seat, rule: nil, compare: true, drift: false)) {
                    Label("Compare With Another Seat", systemImage: "rectangle.split.2x1")
                }
            }
        }
        Section("Related") {
            ForEach(row.related) { related in
                if let item = store.snapshot.reading(related) {
                    ReadingLink(key: related, row: item, now: now, showPanel: true)
                }
            }
            RouteLink(route: .panel(key.panel)) {
                Label("All \(key.panel.title)", systemImage: key.panel.systemImage)
            }
        }
    }
}
