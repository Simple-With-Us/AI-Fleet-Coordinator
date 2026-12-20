import Foundation
import MusterKit
import SwiftUI

@MainActor
struct SeatEvidenceScreen: View {
    let store: CompanionStore
    private let route: EvidenceSessions.Route
    @State private var choosingSeats = false
    @State private var seatQuery = ""
    /// The last grouping this screen built, so a body pass that changes nothing about
    /// the seats, the session or the clock does not walk every check again.
    @State private var derivation = DerivationMemo<DerivationKey, Derivation>()
    @Environment(EvidenceSessions.self) private var sessions
    @Environment(\.horizontalSizeClass) private var width
    @Environment(\.dynamicTypeSize) private var textSize

    private struct DerivationKey: Equatable {
        let seats: [SeatEvidenceSeat]
        let selectedSeats: Set<String>
        let mode: EvidenceSessions.Mode
        let filter: SeatEvidenceFilter
        let differencesOnly: Bool
        let now: Date
    }

    private struct Derivation {
        var matches = [SeatEvidenceMatch]()
        var grouped = [SeatEvidenceComparisonRule]()
        var rules = [SeatEvidenceComparisonRule]()
    }

    private var session: EvidenceSessions.State {
        get { sessions[route] }
        nonmutating set { sessions[route] = newValue }
    }

    init(
        store: CompanionStore, initialSeatID: String? = nil, startsInComparison: Bool = false,
        initialRuleID: String? = nil, startsWithDrift: Bool = false
    ) {
        self.store = store
        route = EvidenceSessions.Route(seatID: initialSeatID, ruleID: initialRuleID,
                                       comparison: startsInComparison, drift: startsWithDrift)
    }

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { timeline in
            let now = timeline.date
            let selection = SeatEvidenceSelection(seats: seats, selectedIDs: session.selectedSeats)
            let comparing = session.mode == .compare
            let derived = derivation.value(for: DerivationKey(
                seats: seats, selectedSeats: session.selectedSeats, mode: session.mode,
                filter: comparing ? .all : activeFilter, differencesOnly: session.differencesOnly, now: now
            )) {
                var made = Derivation()
                made.matches = selection.matches(filter: comparing ? .all : activeFilter, at: now)
                made.grouped = SeatEvidenceComparisonRule.group(made.matches)
                made.rules = made.grouped.filter { rule in
                    !comparing || !session.differencesOnly
                        || rule.showsDifference(selectedSeatCount: selection.seats.count, at: now)
                }
                return made
            }
            let matches = derived.matches
            let grouped = derived.grouped
            let rules = derived.rules
            List {
                RefreshNotice(store: store)
                if showsSample {
                    Label("Sample Evidence", systemImage: "info.circle")
                        .foregroundStyle(MusterColor.metadata)
                } else if inventoryOnly {
                    Label("Server inventory shows installations and versions.  Compliance checks require evidence from the Mac.",
                          systemImage: "shippingbox")
                        .font(.subheadline)
                        .foregroundStyle(MusterColor.metadata)
                }
                if seats.isEmpty {
                    emptyEvidence
                } else {
                    filters(visible: rules.count, total: grouped.count, canCompare: selection.seats.count >= 2)
                    if selection.seats.isEmpty {
                        ContentUnavailableView {
                            Label("No Evidence For Selected Seats", systemImage: "checklist")
                        } actions: {
                            Button("Show All Seats") { session.selectedSeats.removeAll() }
                        }
                    } else if comparing && selection.seats.count < 2 {
                        ContentUnavailableView("Select Two Or More Seats", systemImage: "person.2")
                    } else if comparing && session.differencesOnly && !matches.isEmpty && rules.isEmpty {
                        ContentUnavailableView(
                            "No Differences", systemImage: "checkmark.circle",
                            description: Text(inventoryOnly ? "Reported installations and versions agree for the selected seats."
                                                           : "Reported checks agree for the selected seats.")
                        )
                    } else if !comparing && matches.isEmpty && activeFilter != .all {
                        ContentUnavailableView {
                            Label(inventoryOnly ? "No Matching Items" : "No Matching Checks", systemImage: "line.3.horizontal.decrease")
                        } actions: {
                            Button(inventoryOnly ? "Show All Items" : "Show All Checks") { session.filter = .all }
                        }
                    } else if matches.isEmpty && session.mode != .bySeat {
                        emptyEvidence
                    } else {
                        results(selection: selection, matches: matches, rules: rules, now: now)
                    }
                }
            }
            .accessibilityIdentifier("comparison.list")
        }
        .navigationTitle(inventoryOnly ? "Seat Inventory" : "Compliance Grid")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                RefreshButton(store: store, kind: .seats)
            }
        }
        .navigationDestination(isPresented: Binding(
            get: { session.detailID != nil },
            set: { if !$0 { session.detailID = nil } }
        )) { detail }
        .onChange(of: seats, initial: true) { _, roster in
            openInitialRule(in: roster)
            seedComparison(in: roster)
        }
        .onChange(of: session.mode) { _, _ in
            seedComparison(in: seats)
        }
    }

    private var seats: [SeatEvidenceSeat] {
        if !store.snapshot.seatEvidence.isEmpty { return store.snapshot.seatEvidence }
        #if DEBUG
        if showsSample { return SampleSeatEvidence.seats }
        #endif
        return []
    }

    private var showsSample: Bool {
        #if DEBUG
        store.snapshot.connection == .fixture
        #else
        false
        #endif
    }

    private var inventoryOnly: Bool {
        store.snapshot.showsInventoryOnly
    }

    private var activeFilter: SeatEvidenceFilter {
        inventoryOnly && session.filter == .drifted ? .all : session.filter
    }

    private var kinds: [SeatEvidenceKind] {
        inventoryOnly ? [.inventory] : SeatEvidenceKind.complianceKinds
    }

    private var emptyEvidence: some View {
        ContentUnavailableView(
            inventoryOnly ? "No Inventory Reported" : "No Check Evidence", systemImage: "checklist",
            description: Text(inventoryOnly ? "No inventory items were reported for the selected seats."
                                            : "No host has supplied compliance evidence for this view.")
        )
    }

    private var selectionTitle: String {
        switch session.selectedSeats.count {
        case 0: return "All Seats"
        case 1: return "1 Selected Seat"
        default: return "\(session.selectedSeats.count) Selected Seats"
        }
    }

    private var seatPicker: some View {
        let visible = seats.filter { seat in
            seatQuery.isEmpty || "\(seat.name) \(seat.host)".localizedCaseInsensitiveContains(seatQuery)
        }
        return NavigationStack {
            List {
                Button {
                    session.selectedSeats.removeAll()
                } label: {
                    HStack {
                        Text("All Seats")
                        Spacer()
                        if session.selectedSeats.isEmpty {
                            Image(systemName: "checkmark").accessibilityHidden(true)
                        }
                    }
                    .frame(minHeight: 44).contentShape(Rectangle())
                }
                .accessibilityAddTraits(session.selectedSeats.isEmpty ? .isSelected : [])
                Section {
                    ForEach(visible) { seat in
                        let selected = session.selectedSeats.contains(seat.id)
                        Button {
                            if selected { session.selectedSeats.remove(seat.id) }
                            else { session.selectedSeats.insert(seat.id) }
                        } label: {
                            HStack {
                                VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                                    Text(seat.name).foregroundStyle(.primary)
                                    Text(seat.host).font(.subheadline).foregroundStyle(MusterColor.metadata)
                                }
                                Spacer()
                                Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                                    .foregroundStyle(.tint).accessibilityHidden(true)
                            }
                            .frame(minHeight: 44).contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("\(seat.name), \(seat.host)")
                        .accessibilityAddTraits(selected ? .isSelected : [])
                        .accessibilityIdentifier(showsSample ? "comparison.seat.\(seat.id)" : "comparison.seat")
                    }
                    if visible.isEmpty { ContentUnavailableView.search(text: seatQuery) }
                } header: {
                    MusterSectionHeader(selectionTitle)
                }
            }
            .searchable(text: $seatQuery, prompt: "Seat or host")
            .navigationTitle("Filter Seats")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { choosingSeats = false }
                        .accessibilityIdentifier("comparison.done")
                }
            }
        }
        .presentationDetents([.large])
        .privacySensitive()
    }

    private func filters(visible: Int, total: Int, canCompare: Bool) -> some View {
        let mode = session.differencesOnly ? "Showing Differences" : (inventoryOnly ? "Showing All Items" : "Showing All Checks")
        let noun = inventoryOnly ? (total == 1 ? "Item" : "Items") : (total == 1 ? "Check" : "Checks")
        let count = "\(visible) of \(total) \(noun)"
        let summary = canCompare && total > 0 ? "\(mode) · \(count)" : mode
        return Section {
            Picker("View", selection: Binding(get: { session.mode }, set: { session.mode = $0 })) {
                ForEach(EvidenceSessions.Mode.allCases) { mode in
                    Text(inventoryOnly && mode == .byRule ? "By Item" : mode.rawValue).tag(mode)
                }
            }
            if session.mode == .compare {
                Button {
                    session.differencesOnly.toggle()
                } label: {
                    Label(session.differencesOnly ? (inventoryOnly ? "Show All Items" : "Show All Checks") : "Show Differences",
                          systemImage: session.differencesOnly ? "list.bullet" : "arrow.left.arrow.right")
                }
                .accessibilityValue(summary)
                .accessibilityIdentifier("comparison.toggle")
            } else {
                Picker(inventoryOnly ? "Items" : "Checks", selection: Binding(get: { activeFilter }, set: { session.filter = $0 })) {
                    ForEach(SeatEvidenceFilter.allCases.filter { !inventoryOnly || $0 != .drifted }) { filter in
                        Text(inventoryOnly && filter == .all ? "All Items" : filter.title).tag(filter)
                    }
                }
            }
            Button {
                seatQuery = ""
                choosingSeats = true
            } label: {
                Label(selectionTitle, systemImage: "person.2")
                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            }
            .accessibilityLabel("Filter Seats")
            .accessibilityIdentifier("comparison.seats")
            .accessibilityValue(session.selectedSeats.isEmpty ? "All Seats" : "\(session.selectedSeats.count) Selected")
            .sheet(isPresented: $choosingSeats) { seatPicker }
        } footer: {
            if session.mode == .compare {
                Text(summary).monospacedDigit()
            }
        }
    }

    /// One pass over the matches groups them by seat and kind, so a cell of a matrix
    /// reads its own list instead of filtering every match again.
    private static func cellIndex(
        _ matches: [SeatEvidenceMatch]
    ) -> [String: [SeatEvidenceKind: [SeatEvidenceMatch]]] {
        var cells = [String: [SeatEvidenceKind: [SeatEvidenceMatch]]]()
        for match in matches {
            cells[match.seat.id, default: [:]][match.check.kind, default: []].append(match)
        }
        return cells
    }

    @ViewBuilder
    private func results(
        selection: SeatEvidenceSelection, matches: [SeatEvidenceMatch],
        rules: [SeatEvidenceComparisonRule], now: Date
    ) -> some View {
        let cells = Self.cellIndex(matches)
        switch session.mode {
        case .bySeat:
            if width == .regular && !textSize.isAccessibilitySize {
                seatMatrix(seats: selection.seats, cells: cells, now: now)
            } else {
                ForEach(selection.seats) { seat in
                    Section {
                        ForEach(kinds, id: \.self) { kind in
                            let cell = cells[seat.id]?[kind] ?? []
                            if activeFilter == .all || !cell.isEmpty {
                                DisclosureGroup(kind.title) {
                                    if cell.isEmpty { noReading() }
                                    ForEach(cell) { match in
                                        checkButton(match, leading: match.check.title, now: now)
                                    }
                                }
                            }
                        }
                    } header: {
                        MusterSectionHeader("\(seat.name) · \(seat.host)")
                    } footer: {
                        Text(seatSummary(seat, at: now)).monospacedDigit()
                    }
                }
            }
        case .byRule, .compare:
            if session.mode == .compare && width == .regular && !textSize.isAccessibilitySize
                && selection.seats.count == 2 {
                pairedChecks(seats: selection.seats, rules: rules, now: now)
            } else if session.mode == .compare && width == .regular && !textSize.isAccessibilitySize {
                comparisonMatrix(seats: selection.seats, rules: rules, now: now)
            } else {
                ForEach(rules) { rule in
                    Section {
                        if session.mode == .compare {
                            ForEach(selection.seats) { seat in
                                if let match = rule.matches.first(where: { $0.seat.id == seat.id }) {
                                    checkButton(match, leading: "\(seat.name) · \(seat.host)", now: now)
                                } else {
                                    Text("\(seat.name) · \(seat.host)")
                                    noReading()
                                }
                            }
                        } else {
                            ForEach(rule.matches) { match in
                                checkButton(match, leading: "\(match.seat.name) · \(match.seat.host)", now: now)
                            }
                        }
                    } header: {
                        MusterSectionHeader(ruleHeading(rule))
                            .accessibilityIdentifier(ruleIdentifier(rule))
                    }
                }
            }
        }
    }

    private func ruleIdentifier(_ rule: SeatEvidenceComparisonRule) -> String {
        showsSample ? "comparison.rule.\(rule.id.ruleID)" : "comparison.rule"
    }

    private func ruleHeading(_ rule: SeatEvidenceComparisonRule) -> String {
        if let item = rule.matches.first?.check.inventory {
            return [item.platform, item.item, item.holder].compactMap { $0 }.joined(separator: " · ")
        }
        return rule.title.localizedCaseInsensitiveContains(rule.kind.title) ? rule.title : "\(rule.kind.title) · \(rule.title)"
    }

    private func seatSummary(_ seat: SeatEvidenceSeat, at now: Date) -> String {
        if inventoryOnly {
            let count = seat.checks.count
            return count == 1 ? "1 Item Reported" : "\(count) Items Reported"
        }
        return "\(seat.verifiedCount(at: now)) Of \(seat.checks.count) Checks Verified"
    }

    // The detail column of a portrait iPad can be narrower than three fixed grid cells.
    // Give the rule its own heading and keep both results visible without panning.
    private func pairedChecks(
        seats: [SeatEvidenceSeat], rules: [SeatEvidenceComparisonRule], now: Date
    ) -> some View {
        ForEach(rules) { rule in
            Section {
                HStack(alignment: .top, spacing: MusterSpacing.medium) {
                    ForEach(seats) { seat in
                        VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                            Text(seat.name).font(.subheadline.weight(.semibold))
                            Text(seat.host).font(.caption).foregroundStyle(MusterColor.metadata)
                            if let match = rule.matches.first(where: { $0.seat.id == seat.id }) {
                                checkButton(match, leading: nil, now: now)
                            } else {
                                noReading()
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .topLeading)
                        .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(.vertical, MusterSpacing.xSmall)
            } header: {
                MusterSectionHeader(ruleHeading(rule))
                    .accessibilityIdentifier(ruleIdentifier(rule))
            }
        }
    }

    private func seatMatrix(
        seats: [SeatEvidenceSeat], cells: [String: [SeatEvidenceKind: [SeatEvidenceMatch]]], now: Date
    ) -> some View {
        Section {
            ScrollView(.horizontal) {
                Grid(alignment: .topLeading, horizontalSpacing: MusterSpacing.medium, verticalSpacing: MusterSpacing.medium) {
                    GridRow {
                        columnHeading("Seat")
                        ForEach(kinds, id: \.self) { columnHeading($0.title) }
                    }
                    ForEach(seats) { seat in
                        Divider()
                        GridRow {
                            VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                                Text(seat.name).font(.headline)
                                Text(seat.host)
                                Text(seatSummary(seat, at: now))
                                    .monospacedDigit()
                                    .foregroundStyle(MusterColor.metadata)
                            }
                            .frame(minWidth: 144, alignment: .leading)
                            ForEach(kinds, id: \.self) { kind in
                                VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                                    let cell = cells[seat.id]?[kind] ?? []
                                    if cell.isEmpty {
                                        noReading(seat.checks.contains { $0.kind == kind }
                                                  ? "Excluded By Filter" : nil)
                                    }
                                    ForEach(cell) { match in
                                        checkButton(match, leading: match.check.title, now: now)
                                    }
                                }
                                .frame(minWidth: 144, alignment: .leading)
                            }
                        }
                    }
                }
                .padding(.vertical, MusterSpacing.small)
            }
        } header: {
            MusterSectionHeader(inventoryOnly ? "Seat Inventory" : "Seat Checks")
        }
    }

    private func comparisonMatrix(
        seats: [SeatEvidenceSeat], rules: [SeatEvidenceComparisonRule], now: Date
    ) -> some View {
        Section {
            ScrollView(.horizontal) {
                Grid(alignment: .topLeading, horizontalSpacing: MusterSpacing.medium, verticalSpacing: MusterSpacing.medium) {
                    GridRow {
                        columnHeading(inventoryOnly ? "Item" : "Rule")
                        ForEach(seats) { seat in columnHeading("\(seat.name) · \(seat.host)") }
                    }
                    ForEach(rules) { rule in
                        Divider()
                        GridRow {
                            VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                                Text(inventoryOnly ? ruleHeading(rule) : rule.title).font(.headline)
                                    .accessibilityIdentifier(ruleIdentifier(rule))
                                Text(rule.kind.title).foregroundStyle(MusterColor.metadata)
                            }
                            .frame(minWidth: 144, alignment: .leading)
                            ForEach(seats) { seat in
                                Group {
                                    if let match = rule.matches.first(where: { $0.seat.id == seat.id }) {
                                        checkButton(match, leading: nil, now: now)
                                    } else {
                                        noReading()
                                    }
                                }
                                .frame(minWidth: 144, alignment: .leading)
                            }
                        }
                    }
                }
                .padding(.vertical, MusterSpacing.small)
            }
        } header: {
            MusterSectionHeader(inventoryOnly ? "Compare Inventory" : "Compare Seat Checks")
        }
    }

    private func columnHeading(_ title: String) -> some View {
        Text(title)
            .font(.subheadline.weight(.semibold))
            .frame(minWidth: 144, alignment: .leading)
            .accessibilityAddTraits(.isHeader)
    }

    private func noReading(_ title: String? = nil) -> some View {
        Text(title ?? (inventoryOnly ? "Not Reported" : "No Check Reported")).font(.caption).foregroundStyle(MusterColor.metadata)
    }

    private func checkButton(_ match: SeatEvidenceMatch, leading: String?, now: Date) -> some View {
        var observed: String?
        if session.mode != .bySeat, let observedAt = match.check.observedAt {
            observed = "Observed \(observedAt.formatted(.relative(presentation: .named, unitsStyle: .abbreviated)))"
        }
        return Button {
            open(match)
        } label: {
            MusterRow(title: leading ?? "", detail: proofSummary(match.check), metadata: observed, status: {
                SeatEvidenceBadge(check: match.check, now: now)
            })
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityHint("Shows the reported details for \(match.check.title) on \(match.seat.name)")
    }

    @ViewBuilder
    private var detail: some View {
        TimelineView(.periodic(from: .now, by: 30)) { timeline in
            let now = timeline.date
            let all = SeatEvidenceSelection(seats: seats).matches(filter: .all, at: now)
            let drifts = SeatEvidenceSelection(seats: seats, selectedIDs: session.selectedSeats)
                .matches(filter: .drifted, at: now, orderedByRule: session.mode != .bySeat)
            if let match = all.first(where: { $0.id == session.detailID }) {
                SeatEvidenceDetail(
                    match: match, now: now, drifts: drifts,
                    canShare: !showsSample, showNext: { session.detailID = $0 }
                )
            } else {
                emptyEvidence
            }
        }
    }

    private func open(_ match: SeatEvidenceMatch) {
        session.detailID = match.id
    }

    private func openInitialRule(in seats: [SeatEvidenceSeat]) {
        guard !session.openedInitialRule, let initialRuleID = route.ruleID else { return }
        let selection = SeatEvidenceSelection(seats: seats, selectedIDs: session.selectedSeats)
        if let match = selection.matches(filter: .all, at: .now).first(where: {
            $0.check.ruleID == initialRuleID
        }) {
            session.openedInitialRule = true
            open(match)
        }
    }

    private func seedComparison(in seats: [SeatEvidenceSeat]) {
        guard session.mode == .compare, !session.seededComparison, seats.count >= 2 else { return }
        if session.selectedSeats.count < 2 {
            let alreadySelected = seats.filter { session.selectedSeats.contains($0.id) }
            let others = seats.filter { !session.selectedSeats.contains($0.id) }
            session.selectedSeats = Set((alreadySelected + others).prefix(2).map(\.id))
        }
        session.seededComparison = true
    }
}

private func proofSummary(_ check: SeatEvidenceCheck) -> String {
    if let inventory = check.inventory {
        return [inventory.platform, inventory.holder, inventory.version.map { "Version \($0)" }]
            .compactMap { $0 }.joined(separator: " · ")
    }
    guard check.state != .covered else { return "Covered By Policy" }
    return "Required \(check.required?.rawValue ?? "Unknown") · Achieved \(check.achieved?.rawValue ?? "Unknown")"
}

private struct SeatEvidenceBadge: View {
    let check: SeatEvidenceCheck
    let now: Date

    var body: some View {
        let freshness = check.freshness(at: now)
        VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
            if let inventory = check.inventory {
                StatusPill(style: MusterStatusStyle(tone: .neutral, symbol: "shippingbox", title: inventory.installationTitle))
            } else if freshness != .current && check.state == .passed {
                StatusPill(style: MusterStatusStyle(tone: .neutral, symbol: "clock", title: "Last Report Passed"))
            } else {
                StatusPill(style: MusterStatusStyle(check.state))
            }
            if freshness != .current {
                Text(freshness.title).font(.caption).foregroundStyle(MusterColor.metadata)
            }
        }
    }
}

private struct SeatEvidenceDetail: View {
    let match: SeatEvidenceMatch
    let now: Date
    let drifts: [SeatEvidenceMatch]
    let canShare: Bool
    let showNext: (SeatEvidenceMatch.ID) -> Void

    var body: some View {
        List {
            Section {
                LabeledContent("Seat", value: match.seat.name)
                LabeledContent("Host", value: match.seat.host)
                LabeledContent("Kind", value: match.check.kind.title)
                if let item = match.check.inventory {
                    LabeledContent("Platform", value: item.platform)
                        .textSelection(.enabled)
                    LabeledContent("Item", value: item.item)
                        .textSelection(.enabled)
                    if let holder = item.holder {
                        LabeledContent("Holder", value: holder)
                            .textSelection(.enabled)
                    }
                    LabeledContent("Version", value: item.version ?? "Not Reported")
                } else {
                    LabeledContent("Rule", value: match.check.ruleID)
                        .textSelection(.enabled)
                }
                SeatEvidenceBadge(check: match.check, now: now)
                if let explanation = match.check.explanation { Text(explanation) }
            } header: {
                MusterSectionHeader(match.check.inventory == nil ? "Check" : "Inventory Observation")
            }
            Section {
                LabeledContent("Source", value: match.check.source)
                    .textSelection(.enabled)
                LabeledContent("Freshness", value: match.check.freshness(at: now).title)
                if let observedAt = match.check.observedAt {
                    LabeledContent("Observed", value: Self.observationTime.string(from: observedAt))
                        .monospacedDigit()
                } else {
                    LabeledContent("Observed", value: "Time Unknown")
                }
                if match.check.inventory == nil && match.check.state != .covered {
                    LabeledContent("Required Proof", value: match.check.required?.rawValue ?? "Unknown")
                        .textSelection(.enabled)
                    LabeledContent("Achieved Proof", value: match.check.achieved?.rawValue ?? "Unknown")
                        .textSelection(.enabled)
                }
            } header: {
                MusterSectionHeader("Evidence")
            }
            if match.check.state == .drift {
                driftActions
            }
        }
        .navigationTitle(match.check.title)
        .navigationBarTitleDisplayMode(.inline)
    }

    private static let observationTime: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US")
        formatter.timeZone = TimeZone(identifier: "America/Chicago")
        formatter.dateFormat = "MMM d, yyyy h:mm a"
        return formatter
    }()

    @ViewBuilder
    private var driftActions: some View {
        if canShare, let reference = SeatEvidenceReviewReference(
            subjectID: match.seat.id, ruleID: match.check.ruleID
        ) {
            Section {
                ShareLink(item: reference.shareText) {
                    Label("Share Mac Review Reference", systemImage: "square.and.arrow.up")
                }
                Text("Use the seat and rule to open this check in Muster on your Mac.\u{00A0} Approve the repair and verify the check there.")
                    .font(.footnote)
                    .foregroundStyle(MusterColor.metadata)
            } header: {
                MusterSectionHeader("Review On Mac")
            }
        }
        if let index = drifts.firstIndex(where: { $0.id == match.id }), drifts.count > 1 {
            Section {
                if index + 1 < drifts.count {
                    Button("Next Drift", systemImage: "arrow.right") { showNext(drifts[index + 1].id) }
                }
                if index > 0 {
                    Button("Previous Drift", systemImage: "arrow.left") { showNext(drifts[index - 1].id) }
                }
                Text("Drift \(index + 1) Of \(drifts.count)")
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(MusterColor.metadata)
            } header: {
                MusterSectionHeader("Drift Walkthrough")
            }
        }
    }
}

#if DEBUG
private enum SampleSeatEvidence {
    static let seats: [SeatEvidenceSeat] = [
        sampleSeat("seat-1", "Sample Seat", "Mac", states: [.passed, .unproven, .covered, .passed, .drift, .passed]),
        sampleSeat("seat-2", "Sample Server Seat", "Server", states: [.drift, .passed, .unsupported, .missing, .passed, .unknown])
    ]

    private static func sampleSeat(
        _ id: String, _ name: String, _ host: String, states: [SeatEvidenceState]
    ) -> SeatEvidenceSeat {
        let now = Date.now
        var checks = zip(SeatEvidenceKind.complianceKinds, states).map { kind, state in
            let past = kind == .skills && state == .passed
            return SeatEvidenceCheck(
                ruleID: "sample-\(kind.rawValue)", title: "\(kind.title) Setup",
                kind: kind, state: state, source: "Sample \(host) Engine",
                observedAt: state == .unknown ? nil : now.addingTimeInterval(past ? -7_200 : -120),
                validThrough: now.addingTimeInterval(past ? -3_600 : 600),
                required: state == .covered ? nil : .l2,
                achieved: state == .passed ? .l2 : (state == .unproven ? .l1 : nil),
                explanation: state == .covered ? "A policy exception covers this seat." : nil
            )
        }
        checks.append(SeatEvidenceCheck(
            ruleID: "sample-shared-instructions", title: "Shared Instructions",
            kind: .instructions, state: .passed, source: "Sample \(host) Engine",
            observedAt: now.addingTimeInterval(-120), validThrough: now.addingTimeInterval(600),
            required: .l2, achieved: .l2
        ))
        return SeatEvidenceSeat(id: id, name: name, host: host, checks: checks)
    }
}
#endif
