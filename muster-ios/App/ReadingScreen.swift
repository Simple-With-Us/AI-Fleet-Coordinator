import MusterKit
import SwiftUI

@MainActor
struct PanelScreen: View {
    let store: CompanionStore
    let destination: PhoneDestination
    @Environment(WorkspacePreferences.self) private var preferences

    private var query: Binding<String> {
        Binding(get: { preferences.filters[destination] ?? "" }, set: { preferences.filters[destination] = $0 })
    }

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { tick in
            List {
                panelContent(store.presentation(for: destination, at: tick.date), now: tick.date)
            }
            .refreshable { await store.refreshNow(destination.refreshKind) }
        }
        .searchable(text: query, prompt: "Filter \(destination.title)")
        .navigationTitle(destination.title)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar { toolbarItems }
    }

    /// The panel's rows and their states, kept out of `body` so every expression stays
    /// small enough for the type checker to resolve.
    @ViewBuilder private func panelContent(_ presentation: PanelPresentation, now: Date) -> some View {
        // One pass over the panel's rows answers the filter, the lookup and the order.
        let visible = presentation.index.matching(query.wrappedValue)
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
            Section {
                ForEach(visible) { row in
                    ReadingLink(key: ReadingKey(destination, row.id), row: row, now: now)
                }
            } header: {
                MusterSectionHeader(destination.sourceLine)
            }
        }
    }

    private var pinned: Bool { preferences.pins.contains(destination.id) }

    @ToolbarContentBuilder private var toolbarItems: some ToolbarContent {
        // A button with a modifier is not toolbar content on its own, so each control
        // sits in its own item.
        ToolbarItem(placement: .topBarTrailing) {
            Button {
                preferences.toggle(destination)
            } label: {
                Label(pinned ? "Unpin From Overview" : "Pin to Overview", systemImage: pinned ? "pin.fill" : "pin")
            }
            .accessibilityLabel(pinned ? "Unpin From Overview" : "Pin to Overview")
        }
        ToolbarItem(placement: .topBarTrailing) {
            RefreshButton(store: store, kind: destination.refreshKind)
        }
    }

    @ViewBuilder private var evidenceLinks: some View {
        if [.complianceGrid, .seatDetail, .driftHistory, .seats].contains(destination) {
            let inventory = store.snapshot.showsInventoryOnly
            Section {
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
            } header: {
                MusterSectionHeader(inventory ? "Server Inventory" : "Evidence")
            }
        }
    }
}

@MainActor
struct ReadingScreen: View {
    let store: CompanionStore
    let key: ReadingKey
    @State private var weight = "150"
    @FocusState private var editingWeight: Bool
    @Environment(WorkspacePreferences.self) private var preferences

    var body: some View {
        TimelineView(.periodic(from: .now, by: 15)) { tick in
            List {
                detailContent(row: store.snapshot.reading(key), now: tick.date)
            }
            .accessibilityIdentifier("reading.list")
            .refreshable { await store.refreshNow(key.panel.refreshKind) }
        }
        .navigationTitle(key.panel.title)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar { toolbarItems }
    }

    /// The reading and its states, kept out of `body` so every expression stays small
    /// enough for the type checker to resolve.
    @ViewBuilder private func detailContent(row: ReadingRow?, now: Date) -> some View {
        // The reading answers for itself, in the words every panel uses: its own
        // freshness, the saved copy and the last check that failed.
        let presentation = PanelPresentation(
            rows: row.map { [$0] } ?? [], isLoading: store.isRefreshing,
            lastFetchFailed: store.lastFetchFailed, restoredFromCache: store.restoredFromCache,
            now: now
        )
        ConnectionLine(snapshot: store.snapshot)
        RefreshNotice(store: store)
        if let row = row {
            // A reading that is gone answers with the unavailable content below,
            // so the panel's own empty banner would only repeat it.
            if let banner = presentation.banner {
                PanelBanner(state: presentation.state, text: banner)
            }
            subject(row, at: now)
            ReceiptStorageNotice(store: store)
            actions(row, at: now)
            evidence(row)
            links(row, at: now)
        } else {
            ContentUnavailableView("Reading No Longer Available", systemImage: "rectangle.slash",
                description: Text("Return to the list to see the latest report."))
        }
    }

    @ToolbarContentBuilder private var toolbarItems: some ToolbarContent {
        ToolbarItem(placement: .topBarTrailing) {
            RefreshButton(store: store, kind: key.panel.refreshKind)
        }
        // The number pad has no return key, so the field needs its own way out.
        ToolbarItemGroup(placement: .keyboard) {
            Spacer()
            Button("Done") { editingWeight = false }
        }
    }

    @ViewBuilder private func evidence(_ row: ReadingRow) -> some View {
        if !row.evidence.isEmpty {
            Section {
                ForEach(row.evidence.indices, id: \.self) { index in
                    let field = row.evidence[index]
                    LabeledContent(field.label, value: field.value)
                        .textSelection(.enabled)
                }
            } header: {
                MusterSectionHeader("Evidence")
            }
        }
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
            Text(row.source).font(.subheadline).foregroundStyle(MusterColor.metadata)
            if let stamp = row.observation {
                Timestamp(stamp: stamp, now: now)
                DisclosureGroup("Report Details") {
                    LabeledContent("Generation", value: stamp.generation)
                    LabeledContent("Valid For", value: "\((stamp.validFor / 60).formatted()) minutes")
                        .monospacedDigit()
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
            Section {
                ForEach(receipts.prefix(3)) { receipt in
                    RouteLink(route: .receipt(receipt.id)) {
                        VStack(alignment: .leading) {
                            Text(receipt.title)
                            Text(store.needsFollowUp(receipt) ? store.unitCheckLabel(receipt) : receipt.statusLabel)
                                .font(.subheadline).foregroundStyle(MusterColor.metadata)
                        }
                    }
                }
            } header: {
                MusterSectionHeader("Recent Activity")
            }
        }
        if !row.controls.isEmpty {
            Section {
                ForEach(row.controls) { offer in
                    if case .notRemote(let reason) = offer.kind {
                        VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                            Label(offer.title, systemImage: "lock")
                            Text(reason).font(.footnote).foregroundStyle(MusterColor.metadata)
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
                                .focused($editingWeight)
                            Button("Review CPU Weight") { Task { await store.begin(offer, cpuWeight: proposed) } }
                                .disabled(store.receiptStorageWarning != nil || !(1...10_000).contains(proposed ?? 0)
                                    || row.detail == "Fixture value \(proposed ?? 0)")
                            if let problem = weightProblem {
                                Label(problem, systemImage: "exclamationmark.triangle")
                                    .font(.footnote)
                                    .foregroundStyle(MusterColor.metadata)
                                    .fixedSize(horizontal: false, vertical: true)
                                    .accessibilityElement(children: .combine)
                            }
                            Text("Use 1 through 10,000.  Higher weights give busy workers a larger CPU share.")
                                .font(.footnote).foregroundStyle(MusterColor.metadata)
                        } else {
                            OfferButton(offer: offer) { Task { await store.begin(offer) } }
                                .disabled(store.receiptStorageWarning != nil)
                        }
                    } else if relevant(offer) {
                        VStack(alignment: .leading) {
                            Label(offer.title, systemImage: "lock")
                            Text("A current, authorized reading is required.").font(.footnote).foregroundStyle(MusterColor.metadata)
                        }
                    }
                }
            } header: {
                MusterSectionHeader("Actions")
            } footer: {
                // The preview controls this section used to show changed only local
                // state, so only the note about editing on the Mac is left.
                if row.id == "knob-theme" && store.snapshot.connection == .fixture {
                    Text("The Mac will need to check the current value again before applying an edit.")
                        .font(.footnote).foregroundStyle(MusterColor.metadata)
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

    /// What the CPU weight field says while its text is not a whole number from 1
    /// through 10,000.  It is nil while the text is one, so the hint below it stays
    /// the only line the owner reads.
    private var weightProblem: String? {
        guard let value = Int(weight), (1...10_000).contains(value) else {
            return "Enter a whole number from 1 through 10,000."
        }
        return nil
    }

    @ViewBuilder private func links(_ row: ReadingRow, at now: Date) -> some View {
        if let seat = row.seatID {
            Section {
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
            } header: {
                MusterSectionHeader("Seat Evidence")
            }
        }
        Section {
            ForEach(row.related) { related in
                if let item = store.snapshot.reading(related) {
                    ReadingLink(key: related, row: item, now: now, showPanel: true)
                }
            }
            RouteLink(route: .panel(key.panel)) {
                Label("All \(key.panel.title)", systemImage: key.panel.systemImage)
            }
        } header: {
            MusterSectionHeader("Related")
        }
    }
}
