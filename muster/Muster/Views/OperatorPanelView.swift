import AppKit
import SwiftUI

/// The Operator panel:  the one service on the server that reads Zulip, wakes the right chat and
/// holds the letters.
///
/// From the top:  the header, a banner when the server cannot be reached, three cards (the
/// Eavesdropper, the wake router and the letter registry), the seats the wake router serves, the
/// chats the registry holds, the wakes of the last day, the held-back wakes and the owner queue,
/// the Operator's settings, and a footer.  Every word comes from `OperatorPanelPresentation`,
/// which is plain code with tests;  this view only draws it.
///
/// It reads the server and nothing on the Mac:  `server eavesdropper-status`,
/// `server operator-sessions`, `server operator-wakes` and `server router-health`, together, each
/// kept on its own so a read that fails never blanks another.  It reads when it opens, every
/// minute while it is open and when the Mac wakes, and on Refresh.  Two things here act: the
/// settings section, which coalesces typed edits and authenticates automatically through the shared
/// server command (only verified persistence, readback and runtime application appear Saved), and
/// a live chat's Test Wake button, which goes Show Plan, then Touch ID, through the shared action
/// sheet and sends that one chat a dry-run wake that delivers nothing.
struct OperatorPanelView: View {
    /// Opens the Controls panel, where the Operator's knobs are.
    var openControls: () -> Void = {}

    @ObservedObject private var store = OperatorPanelStore.active
    @ObservedObject private var routerStore = OperatorRouterHealthStore.active
    @State private var seatFilter: OperatorSeatFilter = .all
    @State private var seatSearch: String = ""
    @State private var selectedSeats: Set<String> = []
    @State private var selectedRepos: Set<String> = []
    @State private var wakeGrouping: OperatorWakeGrouping = .newestFirst
    @State private var wakeFilter: OperatorWakeFilter = .all
    @State private var wakeSearch: String = ""
    @State private var showAllWakes: Bool = false
    @State private var collapsedWakeSeats: Set<String> = []

    /// How often the panel reads again while it is open.
    static let rereadSeconds: TimeInterval = 60

    var body: some View {
        VStack(spacing: 0) {
            if let reason = OperatorPanelPresentation.unreachableReason(
                status: store.status, sessions: store.sessions, wakes: store.wakes) {
                FailureBanner(reason: reason, title: OperatorPanelPresentation.unreachableTitle)
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    TimelineView(.periodic(from: .now, by: 10)) { context in
                        VStack(alignment: .leading, spacing: 14) {
                            header(now: context.date)
                            readings(now: context.date)
                        }
                    }
                    SectionPanel(title: "Settings") {
                        ServerListenerSettingsSection()
                    }
                    footer
                }
                .padding(.horizontal, 22)
                .padding(.vertical, 18)
            }
        }
        .rereadsOnTickAndWake(every: Self.rereadSeconds) {
            await Self.readEverything(store)
        }
    }

    /// Reads every server answer the panel shows, together:  the three of the store, and the
    /// Settings section's.  A read in progress is joined, never started twice.
    static func readEverything(_ store: OperatorPanelStore) async {
        async let panel: Void = store.refresh()
        async let router: Void = OperatorRouterHealthStore.active.refresh()
        async let settings: Void = ServerListenerSettingsStore.shared.refresh()
        _ = await (panel, router, settings)
    }

    // MARK: The header

    private func header(now: Date) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(OperatorPanelCopy.heading)
                .font(.title2.weight(.semibold))
                .accessibilityAddTraits(.isHeader)
            Spacer()
            Text(headerAge(now: now))
                .font(.caption)
                .foregroundStyle(.secondary)
            if store.loading { ProgressView().controlSize(.small) }
            Button {
                Task { await Self.readEverything(store) }
            } label: {
                Label("Refresh", systemImage: "arrow.clockwise")
            }
            .disabled(store.loading)
            .help("Reads the Operator on the server again.")
        }
    }

    /// "Refreshed Ns ago" only when that refresh read something;  otherwise it says it tried.
    private func headerAge(now: Date) -> String {
        if let readAt = store.readAt { return "Refreshed \(OperatorPanelText.relative(readAt, now: now))" }
        if let triedAt = store.triedAt { return "Tried \(OperatorPanelText.relative(triedAt, now: now)), nothing was read" }
        return "Not read yet"
    }

    // MARK: What the server says

    @ViewBuilder
    private func readings(now: Date) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top, spacing: 12) {
                OperatorCardView(card: OperatorPanelPresentation.eavesdropper(store.status, now: now))
                OperatorCardView(card: OperatorPanelPresentation.routerCard(
                    health: routerStore.reading, wakes: store.wakes, status: store.status, now: now))
            }
            // One height for the pair, whatever each says.
            .fixedSize(horizontal: false, vertical: true)
            HStack(alignment: .top, spacing: 12) {
                OperatorCardView(card: OperatorPanelPresentation.registry(sessions: store.sessions, status: store.status, now: now))
                OperatorCardView(card: OperatorPanelPresentation.linearComments(store.status, now: now))
            }
            .fixedSize(horizontal: false, vertical: true)
            let warnings = OperatorPanelPresentation.registryWarnings(sessions: store.sessions, status: store.status, now: now)
            if !warnings.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(warnings, id: \.self) { warning in
                        Label {
                            Text(warning).fixedSize(horizontal: false, vertical: true)
                        } icon: {
                            Image(systemName: "exclamationmark.triangle.fill").accessibilityHidden(true)
                        }
                        .font(.caption)
                        .foregroundStyle(Color.orange)
                    }
                }
            }
            OperatorRouterSeatsSection(reading: routerStore.reading, status: store.status, now: now)
            OperatorPauseSection(status: store.status?.currentStatus(now: now))
            seatsAndChats(now: now)
            recentWakes(now: now)
            OperatorQueuesSection(wakes: store.wakes, now: now)
        }
    }

    @ViewBuilder
    private func seatsAndChats(now: Date) -> some View {
        SectionPanel(title: OperatorPanelCopy.seatsHeading, subtitle: "Live chats first, newest first.") {
            switch store.sessions {
            case nil:
                EmptyNote(text: "Reading the letter registry\u{2026}")
            case .unreachable(let why)?, .unavailable(let why)?:
                EmptyNote(text: why)
            case .read(let document)?:
                let table = OperatorPanelPresentation.seatsTable(
                    document,
                    status: store.status,
                    now: now,
                    limit: Int.max,
                    filter: seatFilter,
                    search: seatSearch,
                    seats: selectedSeats,
                    repos: selectedRepos
                )
                VStack(alignment: .leading, spacing: 8) {
                    seatsToolbar(table: table, sessions: document.sessions)
                        .onChange(of: document.sessions) { sessions in
                            // A chat that left the registry must not keep filtering:  prune the
                            // picks the menu can no longer show.
                            selectedSeats.formIntersection(Set(sessions.map(\.seat)))
                            var repos = Set(sessions.compactMap { $0.project }.filter { !$0.isEmpty })
                            if sessions.contains(where: { ($0.project ?? "").isEmpty }) { repos.insert("") }
                            selectedRepos.formIntersection(repos)
                        }
                    if table.rows.isEmpty {
                        if document.sessions.isEmpty {
                            EmptyNote(text: "The registry holds no chats.")
                        } else {
                            HStack(spacing: 8) {
                                Text("No chats match the current filter.")
                                    .font(.callout)
                                    .foregroundStyle(.secondary)
                                Button("Reset Filters") {
                                    seatFilter = .all
                                    seatSearch = ""
                                    selectedSeats.removeAll()
                                    selectedRepos.removeAll()
                                }
                                .buttonStyle(.link)
                            }
                        }
                    } else {
                        chatTable(table.rows)
                    }
                    if let note = table.note {
                        Text(note)
                            .font(.caption)
                            .foregroundStyle(.orange)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        }
    }

    private func chatTable(_ rows: [OperatorSeatRow]) -> some View {
        let table = LazyVStack(alignment: .leading, spacing: 4) {
            OperatorSeatHeader()
            Divider()
            ForEach(rows) { OperatorSeatRowView(row: $0) }
        }
        .frame(minWidth: OperatorColumns.chatTableWidth, alignment: .leading)

        return ViewThatFits(in: .horizontal) {
            table
            VStack(alignment: .leading, spacing: 6) {
                Label("Scroll horizontally for Last Seen and Actions.", systemImage: "arrow.left.and.right")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                ScrollView(.horizontal) {
                    table
                        .padding(.bottom, 8)
                }
                .scrollIndicators(.visible, axes: .horizontal)
                .accessibilityIdentifier("operator-chat-table-scroll")
            }
        }
    }

    private func seatsToolbar(table: OperatorSeatsTable, sessions: [OperatorSession]) -> some View {
        let seatOptions = Array(Set(sessions.map(\.seat))).sorted()
        var repoOptions = Array(Set(sessions.compactMap { $0.project }.filter { !$0.isEmpty })).sorted()
        if sessions.contains(where: { ($0.project ?? "").isEmpty }) { repoOptions.append("") }
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                MusterSearchField(prompt: "Search seat, letter, title, repo, or issue\u{2026}", text: $seatSearch)
                Picker("Filter", selection: $seatFilter) {
                    ForEach(OperatorSeatFilter.allCases) { option in
                        Text(option.label).tag(option)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .fixedSize()
            }
            HStack(spacing: 8) {
                seatRepoMenu(title: "Seats", options: seatOptions, selected: $selectedSeats)
                seatRepoMenu(title: "Repos", options: repoOptions, selected: $selectedRepos)
                Spacer()
                if table.totalMatchingCount > 0 {
                    Text("\(table.totalMatchingCount) chats")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    /// One dropdown listing every value of a row field.  Each value is a checkmark toggle,  so a
    /// tap picks it and a second tap drops it again;  the All row on top clears every pick at
    /// once.  An empty selection means every value matches.
    private func seatRepoMenu(title: String, options: [String], selected: Binding<Set<String>>) -> some View {
        Menu {
            Button {
                selected.wrappedValue.removeAll()
            } label: {
                if selected.wrappedValue.isEmpty {
                    Label("All", systemImage: "checkmark")
                } else {
                    Text("All")
                }
            }
            Divider()
            ForEach(options, id: \.self) { option in
                let label = option.isEmpty ? "Repo Unknown" : option
                Toggle(label, isOn: Binding(
                    get: { selected.wrappedValue.contains(option) },
                    set: { picked in
                        if picked { selected.wrappedValue.insert(option) } else { selected.wrappedValue.remove(option) }
                    }
                ))
            }
        } label: {
            Text(selected.wrappedValue.isEmpty ? "\(title): All" : "\(title): \(selected.wrappedValue.count)")
                .font(.callout)
        }
        .fixedSize()
    }



    @ViewBuilder
    private func recentWakes(now: Date) -> some View {
        SectionPanel(title: OperatorPanelCopy.wakesHeading, subtitle: "The last 24 hours, newest first.") {
            switch store.wakes {
            case nil:
                EmptyNote(text: "Reading the wake record\u{2026}")
            case .unreachable(let why)?, .unavailable(let why)?:
                EmptyNote(text: why)
            case .read(let document)?:
                let table = OperatorPanelPresentation.wakesTable(
                    document,
                    now: now,
                    limit: showAllWakes ? Int.max : OperatorPanelPresentation.wakeRowLimit,
                    filter: wakeFilter,
                    search: wakeSearch,
                    grouping: wakeGrouping
                )
                VStack(alignment: .leading, spacing: 8) {
                    wakesToolbar(table: table)
                    if let emptyState = table.emptyState {
                        wakeEmptyState(emptyState)
                    } else if wakeGrouping == .newestFirst {
                        VStack(alignment: .leading, spacing: 4) {
                            OperatorWakeHeader()
                            Divider()
                            ForEach(table.rows) { OperatorWakeRowView(row: $0) }
                        }
                    } else {
                        VStack(alignment: .leading, spacing: 8) {
                            ForEach(table.seatGroups) { group in
                                wakeGroupView(group)
                            }
                        }
                    }
                    if !showAllWakes && table.loadedMoreCount > 0 {
                        Button("Show All \(table.totalLoadedCount) Loaded Wakes (\(table.loadedMoreCount) More)") {
                            showAllWakes = true
                        }
                        .font(.caption.weight(.medium))
                        .buttonStyle(.link)
                    } else if showAllWakes && table.totalLoadedCount > OperatorPanelPresentation.wakeRowLimit {
                        Button("Show First \(OperatorPanelPresentation.wakeRowLimit)") {
                            showAllWakes = false
                        }
                        .font(.caption.weight(.medium))
                        .buttonStyle(.link)
                    }
                    if table.unloadedServerCount > 0 {
                        Text("The server counted \(table.unloadedServerCount) additional wakes without returning rows for them.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if let summary = table.summary {
                        Text(summary)
                            .font(.callout)
                    }
                    ForEach(table.notes, id: \.self) { note in
                        Text(note)
                            .font(.caption)
                            .foregroundStyle(.orange)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func wakeEmptyState(_ state: OperatorWakesTable.EmptyState) -> some View {
        switch state {
        case .noWakes:
            EmptyNote(text: "No wakes were recorded for this period.")
        case .noMatches:
            HStack(spacing: 8) {
                EmptyNote(text: "No loaded wakes match the current filter.")
                Button("Reset Filters") {
                    wakeFilter = .all
                    wakeSearch = ""
                }
                .buttonStyle(.link)
            }
        case .noRowsLoaded:
            EmptyNote(text: "The server reported wakes but returned no rows for them.")
        case .incomplete:
            EmptyNote(text: "The wake record is incomplete, so the total is unknown.")
        }
    }

    private func wakesToolbar(table: OperatorWakesTable) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                MusterSearchField(prompt: "Filter seat, state, or reason\u{2026}", text: $wakeSearch)
                Picker("Filter", selection: $wakeFilter) {
                    ForEach(OperatorWakeFilter.allCases) { option in
                        Text(option.label).tag(option)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .fixedSize()
            }
            HStack(spacing: 8) {
                Picker("Group", selection: $wakeGrouping) {
                    ForEach(OperatorWakeGrouping.allCases) { option in
                        Text(option.label).tag(option)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .fixedSize()
                Spacer()
                if table.totalLoadedCount > 0 {
                    Text("Showing \(table.rows.count) of \(table.totalLoadedCount) loaded")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                if wakeGrouping == .bySeat && !table.seatGroups.isEmpty {
                    let allCollapsed = table.seatGroups.allSatisfy { collapsedWakeSeats.contains($0.id) }
                    Button(allCollapsed ? "Expand All" : "Collapse All") {
                        if allCollapsed {
                            collapsedWakeSeats.removeAll()
                        } else {
                            collapsedWakeSeats = Set(table.seatGroups.map(\.id))
                        }
                    }
                    .font(.caption)
                    .buttonStyle(.link)
                }
            }
        }
    }

    private func wakeGroupView(_ group: OperatorWakeSeatGroup) -> some View {
        let isCollapsed = collapsedWakeSeats.contains(group.id)
        var badges = [MusterBadgeSpec(text: "\(group.rows.count)", color: .secondary)]
        if group.problemCount > 0 {
            badges.append(MusterBadgeSpec(text: "\(group.problemCount) attention", color: .orange))
        }
        return VStack(alignment: .leading, spacing: 6) {
            MusterGroupHeaderButton(
                title: group.seat,
                isExpanded: !isCollapsed,
                summary: nil,
                badges: badges
            ) {
                if isCollapsed {
                    collapsedWakeSeats.remove(group.id)
                } else {
                    collapsedWakeSeats.insert(group.id)
                }
            }
            if !isCollapsed {
                VStack(alignment: .leading, spacing: 4) {
                    OperatorWakeHeader()
                    Divider()
                    ForEach(group.rows) { OperatorWakeRowView(row: $0) }
                }
                .padding(.leading, 14)
            }
        }
    }

    // MARK: The footer

    private var footer: some View {
        HStack(spacing: 6) {
            Text(OperatorPanelCopy.retiredListener)
                .font(.caption)
                .foregroundStyle(.secondary)
            Button(OperatorPanelCopy.controlsPointer) { openControls() }
                .buttonStyle(.link)
                .font(.caption)
                .help("Opens Controls, where the Operator's knobs are pinned in their own section.")
            Spacer(minLength: 0)
        }
    }
}

// MARK: - Pieces

private extension OperatorTone {
    var tint: Color {
        switch self {
        case .good: return .green
        case .warning: return .orange
        case .bad: return .red
        case .neutral: return .secondary
        }
    }

    var symbol: String {
        switch self {
        case .good: return "checkmark.circle.fill"
        case .warning: return "exclamationmark.triangle.fill"
        case .bad: return "xmark.octagon.fill"
        case .neutral: return "questionmark.circle"
        }
    }
}

/// One of the three cards:  its title, its state in words with a symbol that matches, and its lines.
private struct OperatorCardView: View {
    let card: OperatorStatusCard

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(card.title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            Label {
                Text(card.state).font(.title3.weight(.semibold))
            } icon: {
                Image(systemName: card.tone.symbol).accessibilityHidden(true)
            }
            .foregroundStyle(card.tone.tint)
            ForEach(card.lines, id: \.self) { line in
                Text(line)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
        .overlay {
            RoundedRectangle(cornerRadius: 12)
                .strokeBorder(.quaternary, lineWidth: 1)
        }
        .accessibilityElement(children: .combine)
    }
}

/// A table cell:  its words in the tone's colour, and why in the tooltip.
private struct OperatorCellView: View {
    let cell: OperatorCell

    var body: some View {
        Text(cell.text)
            .font(.system(size: 11, weight: cell.tone == .neutral ? .regular : .medium))
            .foregroundStyle(cell.tone == .neutral ? Color.secondary : cell.tone.tint)
            .lineLimit(1)
            .truncationMode(.tail)
            .help(cell.help)
    }
}

private enum OperatorColumns {
    static let spacing: CGFloat = 8
    static let seat: CGFloat = 105
    static let letter: CGFloat = 52
    static let platform: CGFloat = 76
    static let title: CGFloat = 150
    static let repo: CGFloat = 110
    static let host: CGFloat = 50
    static let state: CGFloat = 66
    static let wake: CGFloat = 98
    static let router: CGFloat = 108
    static let lastSeen: CGFloat = 94
    static let actions: CGFloat = 80
    static let time: CGFloat = 140
    static var chatTableWidth: CGFloat {
        let columns = [seat, letter, platform, title, repo, host, state, wake, router, lastSeen, actions]
        return columns.reduce(0, +) + CGFloat(columns.count - 1) * spacing
    }
}

private struct OperatorSeatHeader: View {
    var body: some View {
        HStack(spacing: OperatorColumns.spacing) {
            header("Seat", OperatorColumns.seat)
            header("Letter", OperatorColumns.letter)
            header("Platform", OperatorColumns.platform)
            header("Title", OperatorColumns.title)
            header("Repo", OperatorColumns.repo)
            header("Host", OperatorColumns.host)
            header("State", OperatorColumns.state)
            header("Wake", OperatorColumns.wake)
            header("Router", OperatorColumns.router)
            header("Last Seen", OperatorColumns.lastSeen)
            header("Actions", OperatorColumns.actions)
        }
    }

    private func header(_ title: String, _ width: CGFloat) -> some View {
        Text(title)
            .font(.caption2.weight(.semibold))
            .foregroundStyle(.secondary)
            .frame(width: width, alignment: .leading)
    }
}

private struct OperatorSeatRowView: View {
    let row: OperatorSeatRow
    @ObservedObject private var controller = OpsController.shared
    @ObservedObject private var router = OperatorRouterHealthStore.active

    /// The chat a Test Wake button would address:  a live chat the registry names exactly, of a
    /// seat the router says it serves.  Nil hides the button.
    private var testTarget: OperatorWakeTarget? {
        guard let target = row.testTarget, router.isRouted(row.seat) else { return nil }
        return target
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: OperatorColumns.spacing) {
                Text(row.seat)
                    .font(.system(size: 11, design: .monospaced).weight(.semibold))
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .frame(width: OperatorColumns.seat, alignment: .leading)
                Text(row.letter)
                    .font(.system(size: 11, design: .monospaced))
                    .frame(width: OperatorColumns.letter, alignment: .leading)
                Text(row.platform)
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .frame(width: OperatorColumns.platform, alignment: .leading)
                Text(row.title.isEmpty ? OperatorPanelText.none : row.title)
                    .font(.system(size: 11))
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .frame(width: OperatorColumns.title, alignment: .leading)
                    .help(row.title)
                Text(row.project.isEmpty ? OperatorPanelText.none : row.project)
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .frame(width: OperatorColumns.repo, alignment: .leading)
                    .help(row.project)
                Text(row.host)
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .frame(width: OperatorColumns.host, alignment: .leading)
                OperatorCellView(cell: row.state)
                    .frame(width: OperatorColumns.state, alignment: .leading)
                OperatorCellView(cell: row.wake)
                    .frame(width: OperatorColumns.wake, alignment: .leading)
                OperatorCellView(cell: row.router)
                    .frame(width: OperatorColumns.router, alignment: .leading)
                Text(row.lastSeen)
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .frame(width: OperatorColumns.lastSeen, alignment: .leading)
                Group {
                    if let target = testTarget {
                        // The plan names this one chat before any action.
                        Button("Test Wake") {
                            controller.plan(.testWake(target))
                        }
                        .controlSize(.mini)
                        .disabled(controller.refusesNewPlan)
                        .accessibilityLabel("Test Wake for \(target.name)")
                        .help("Plan one dry-run wake addressed to \(target.name).\u{00A0} The router picks as for a real wake and delivers nothing.")
                    } else {
                        Color.clear.frame(height: 0)
                            .accessibilityHidden(true)
                    }
                }
                .frame(width: OperatorColumns.actions, alignment: .leading)
            }
            if !row.issues.isEmpty {
                Text("Issues: " + row.issues.joined(separator: " · "))
                    .font(.caption2)
                    .foregroundStyle(.orange)
                    .padding(.leading, 8)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.vertical, 2)
        .textSelection(.enabled)
        .contextMenu {
            Button("Copy Seat & Letter") {
                MusterClipboard.copy("\(row.seat) \(row.letter) (\(row.platform), \(row.host))")
            }
            Button("Copy Seat Name") {
                MusterClipboard.copy(row.seat)
            }
        }
    }
}

private struct OperatorWakeHeader: View {
    var body: some View {
        HStack(spacing: 8) {
            header("Time", OperatorColumns.time)
            header("Seat", OperatorColumns.seat)
            header("State", OperatorColumns.wake)
            header("Reason", nil)
        }
    }

    private func header(_ title: String, _ width: CGFloat?) -> some View {
        Text(title)
            .font(.caption2.weight(.semibold))
            .foregroundStyle(.secondary)
            .frame(width: width, alignment: .leading)
            .frame(maxWidth: width == nil ? .infinity : nil, alignment: .leading)
    }
}

private struct OperatorWakeRowView: View {
    let row: OperatorWakeLine

    var body: some View {
        HStack(spacing: 8) {
            Text(row.time)
                .font(.system(size: 11))
                .foregroundStyle(.secondary)
                .lineLimit(1)
                .frame(width: OperatorColumns.time, alignment: .leading)
            Text(row.seat)
                .font(.system(size: 11, design: .monospaced).weight(.semibold))
                .lineLimit(1)
                .truncationMode(.middle)
                .frame(width: OperatorColumns.seat, alignment: .leading)
            OperatorCellView(cell: row.state)
                .frame(width: OperatorColumns.wake, alignment: .leading)
            Text(row.reason)
                .font(.system(size: 11))
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.vertical, 2)
        .textSelection(.enabled)
        .contextMenu {
            Button("Copy Wake Summary") {
                MusterClipboard.copy("\(row.time) \(row.seat) — \(row.state.text): \(row.reason)")
            }
            Button("Copy Seat Name") {
                MusterClipboard.copy(row.seat)
            }
        }
    }
}

// MARK: - Shared UI controls

enum MusterClipboard {
    static func copy(_ text: String) {
        let pasteboard = NSPasteboard.general
        pasteboard.clearContents()
        pasteboard.setString(text, forType: .string)
    }
}

struct MusterSearchField: View {
    let prompt: String
    @Binding var text: String
    @FocusState private var fieldFocused: Bool

    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: "magnifyingglass")
                .font(.caption)
                .foregroundStyle(.secondary)
                .accessibilityHidden(true)
            TextField(prompt, text: $text)
                .textFieldStyle(.roundedBorder)
                .focused($fieldFocused)
            if !text.isEmpty {
                Button("Clear Search", systemImage: "xmark.circle.fill") {
                    text = ""
                    fieldFocused = true
                }
                .labelStyle(.iconOnly)
                .font(.caption)
                .foregroundStyle(.secondary)
                .buttonStyle(.plain)
                .help("Clear Search")
            }
        }
    }
}

struct MusterBadgeSpec: Hashable {
    let text: String
    let color: Color
}

struct MusterCountBadge: View {
    let text: String
    let color: Color

    var body: some View {
        Text(text)
            .font(.caption2.weight(.medium))
            .foregroundStyle(color == .secondary ? Color.primary.opacity(0.75) : color)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(color.opacity(0.12), in: Capsule())
    }
}

struct MusterGroupHeaderButton: View {
    let title: String
    let isExpanded: Bool
    let summary: String?
    let badges: [MusterBadgeSpec]
    let toggle: () -> Void

    var body: some View {
        Button(action: toggle) {
            HStack(spacing: 8) {
                Image(systemName: isExpanded ? "chevron.down" : "chevron.right")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .frame(width: 10)
                    .accessibilityHidden(true)
                Text(title)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.primary)
                ForEach(badges, id: \.self) { badge in
                    MusterCountBadge(text: badge.text, color: badge.color)
                }
                if let summary, !summary.isEmpty {
                    Text(summary)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
                Spacer()
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 5)
            .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 6))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityValue(isExpanded ? Text("Expanded") : Text("Collapsed"))
        .accessibilityAddTraits(.isHeader)
    }
}
