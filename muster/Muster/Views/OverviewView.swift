import SwiftUI

/// Both machines at a glance,  then the seat setup the Mac checks,  each one a way into
/// the panel that holds its rows.
///
/// The two place cards are built from the menu's own summary of each place,  so the
/// Overview and the menu say the same thing in the same words.  The counts come off the
/// store's cells,  which are the same cells the grid paints,  so the Overview cannot
/// disagree with the grid it points at.  A run that could not be trusted leaves every
/// engine count unknown:  the store has cleared its results,  and a count of zero would
/// read as a fleet with nothing wrong.
struct OverviewView: View {
    @EnvironmentObject private var store: FleetStore
    @EnvironmentObject private var monitor: DriftMonitor
    @EnvironmentObject private var watch: PlaceWatch
    let menu: MachineMenu
    let attention: [MusterDestination: PanelAttention]
    @Binding var selection: MusterDestination
    /// The filter a count card asks the grid to open on.  The window holds it.
    @Binding var gridRequest: GridStateFilter?

    /// True unless the last trusted seat check is older than its window,  as after a long
    /// sleep.  An old check's counts are not current,  so they read as not known until a new
    /// one lands.
    ///
    /// It is measured from `DriftMonitor.lastTrustedRunAt` (GRID-33):  the counts and the
    /// verdict on screen are only ever a trusted run's,  and a run that could not be trusted
    /// clears them,  so its landing time says nothing about how old they are.  The "Last
    /// checked" line beside the verdict still says when any check last landed.
    private var seatCheckIsCurrent: Bool {
        RunVerdict.isCurrent(lastTrustedAt: monitor.lastTrustedRunAt, now: watch.now)
    }

    /// The counts,  kept while a run checks again:  the store keeps the last answer on
    /// screen then,  so the counts are that answer's and do not go to dashes every run.  A
    /// cell being checked with no earlier answer is not a finding yet,  so it is not counted.
    private var counts: OverviewCounts {
        OverviewCounts.make(
            cells: store.cells.filter { !$0.isCheckingWithNoAnswer },
            trusted: GridPresentation.engineAnswerShown(phase: store.phase, showingLastAnswer: store.isShowingLastAnswer)
                && seatCheckIsCurrent,
            commonCheckedAt: store.commonCheckedAt
        )
    }

    var body: some View {
        let counts = self.counts
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                hostCards(counts)

                LazyVGrid(columns: [GridItem(.adaptive(minimum: 185), spacing: 12)], spacing: 12) {
                    quickDestinationCard(.operator, detail: "Letter registry, live chats & wakes")
                    quickDestinationCard(.seats, detail: "Seat leases, sessions & quota")
                    quickDestinationCard(.appsAndWork, detail: "Apps, pull requests & claims")
                    quickDestinationCard(.actionHistory, detail: "Audit log of actions")
                }

                Divider()
                VStack(alignment: .leading, spacing: 2) {
                    Label("Seat Setup \(FleetHost.mac.onTitle)", systemImage: "square.grid.3x3")
                        .font(.title3.weight(.semibold))
                    // The counts below prove the Mac's config and nothing else.
                    Text(GridPresentation.overviewScope)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                VStack(alignment: .leading, spacing: 4) {
                    verdictRow
                    if seatCheckIsCurrent,
                       let meaning = RunVerdict.meaning(phase: store.phase, verdict: store.summary?.overallVerdict) {
                        Text(meaning)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 170), spacing: 12)], spacing: 12) {
                    countCard(
                        title: "Red Cells",
                        systemImage: "square.grid.3x3",
                        count: counts.red,
                        tint: counts.red.map { $0 > 0 ? .red : .secondary } ?? .secondary,
                        lines: counts.redBreakdown ?? [],
                        filter: .red
                    )
                    countCard(
                        title: "Drifted",
                        systemImage: "arrow.left.arrow.right",
                        count: counts.drift,
                        tint: counts.drift.map { $0 > 0 ? .orange : .secondary } ?? .secondary,
                        lines: ["Differs from what the fleet expects"],
                        filter: .drift
                    )
                    countCard(
                        title: "Unproven",
                        systemImage: "questionmark.diamond",
                        count: counts.unproven,
                        tint: counts.unproven.map { $0 > 0 ? .orange : .secondary } ?? .secondary,
                        lines: ["Checked, but the check could not prove it"],
                        filter: .unproven
                    )
                    // A result checked at another time is not a fault,  so this card has no
                    // warning colour:  the engine's own rules say whether a result is too old.
                    countCard(
                        title: GridStateFilter.checkedAtAnotherTime.rawValue,
                        systemImage: "clock",
                        count: counts.stale,
                        tint: .secondary,
                        lines: ["Results from another time than the rest of this check"],
                        filter: .checkedAtAnotherTime
                    )
                    OverviewCardButton(hint: "Opens \(MusterDestination.driftHistory.title)") {
                        selection = .driftHistory
                    } label: {
                        cardBody(
                            title: "Drift History",
                            systemImage: "exclamationmark.triangle",
                            count: monitor.transitions.count,
                            tint: .secondary,
                            lines: ["Times something went red"]
                        )
                    }
                }
                watchLine
            }
            .padding(24)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func quickDestinationCard(_ destination: MusterDestination, detail: String) -> some View {
        OverviewCardButton(hint: "Opens \(destination.title)") {
            selection = destination
        } label: {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Label(destination.title, systemImage: destination.systemImage)
                        .font(.headline)
                        .lineLimit(1)
                    Spacer()
                    Image(systemName: "chevron.right")
                        .foregroundStyle(.tertiary)
                        .accessibilityHidden(true)
                }
                Text(detail)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    // MARK: The two places

    private func hostCards(_ counts: OverviewCounts) -> some View {
        let mac = placeCard(menu.macCard) {
            hostShortcut(.services, status: attention[.services])
            hostShortcut(.macAgents, status: agentAttention)
            hostShortcut(.complianceGrid, status: attention[.complianceGrid], filter: seatFilter(counts))
            if menu.server.fetchStopped {
                hostShortcut(.serverStatus, title: "Server Report Collection")
            }
        }
        let server = placeCard(menu.serverCard, lineLimit: 3) {
            hostShortcut(.serverStatus)
        }
        let columns = Array(repeating: GridItem(.flexible(), spacing: 12, alignment: .topLeading), count: 2)
        return LazyVGrid(columns: columns, spacing: 12) {
            mac
            server
        }
    }

    /// Keep the menu's overall health and source timestamps alongside separate drill-downs.
    private func placeCard<Shortcuts: View>(_ card: PlaceCard, lineLimit: Int = 1,
                                           @ViewBuilder shortcuts: () -> Shortcuts) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Label(card.host.heading, systemImage: card.host.systemImage)
                .font(.headline)
                .accessibilityAddTraits(.isHeader)
            PlaceHealthLabel(health: card.health, font: .title3.weight(.semibold))
            ForEach(Array(card.lines.prefix(lineLimit).enumerated()), id: \.offset) { _, source in
                Text(source)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Divider()
            VStack(spacing: 2, content: shortcuts)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .padding(14)
        .background(.background, in: RoundedRectangle(cornerRadius: 12))
        .overlay {
            RoundedRectangle(cornerRadius: 12)
                .strokeBorder(Color.secondary.opacity(0.3), lineWidth: 1)
                .allowsHitTesting(false)
        }
    }

    private func hostShortcut(_ destination: MusterDestination, title: String? = nil,
                              status: PanelAttention? = nil, filter: GridStateFilter? = nil) -> some View {
        Button {
            if destination == .complianceGrid { gridRequest = filter }
            selection = destination
        } label: {
            HStack(spacing: 6) {
                Label(title ?? destination.title, systemImage: destination.systemImage)
                Spacer(minLength: 0)
                if let status {
                    Text(status.badge)
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(.secondary)
                }
                Image(systemName: "chevron.right")
                    .font(.caption)
                    .foregroundStyle(.tertiary)
                    .accessibilityHidden(true)
            }
            .font(.callout)
            .frame(maxWidth: .infinity, minHeight: 24, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title ?? destination.title)
        .accessibilityValue(status?.words ?? "")
        .help(status?.words ?? "")
    }

    private var agentAttention: PanelAttention? {
        guard let reading = watch.macServices?.aged(at: watch.now), reading.isCurrent, reading.problem == nil else {
            return PanelAttention(badge: "?", words: "The Mac's background agent report is unavailable or out of date.")
        }
        let count = reading.agents.filter { $0.state == .drift }.count
        let incomplete = reading.unreadCount > 0 || reading.agents.isEmpty
        guard count > 0 else {
            return incomplete ? PanelAttention(badge: "?", words: "Background agent status is incomplete.") : nil
        }
        let words = count == 1 ? "1 agent needs attention" : "\(count) agents need attention"
        return PanelAttention(badge: incomplete ? "\(count)+" : "\(count)",
                              words: incomplete ? "\(words), and some could not be read." : "\(words).")
    }

    private func seatFilter(_ counts: OverviewCounts) -> GridStateFilter? {
        let findings = (counts.red ?? 0) + (counts.drift ?? 0) + (counts.unproven ?? 0)
        return findings > 0 ? .attention : nil
    }

    // MARK: The seat setup

    /// The verdict,  its failing count and when the Mac last checked.
    private var verdictRow: some View {
        HStack(spacing: 10) {
            RunVerdictLabel(verdict: RunVerdict.make(
                phase: store.phase, verdict: store.summary?.overallVerdict, isCurrent: seatCheckIsCurrent))
            if seatCheckIsCurrent, let failing = RunVerdict.failingText(store.summary) {
                Text(failing)
                    .font(.callout)
                    .foregroundStyle(.secondary)
            } else if store.phase == .running {
                ProgressView().controlSize(.small)
            }
            Spacer()
            // With its age and a day word,  at the menu's own moment,  so a check from last
            // night never reads as this morning's,  and an old one says it is not current.
            if let line = SeatCheckFreshness.overviewLine(checkedAt: monitor.lastRunAt, now: watch.now) {
                let current = monitor.lastRunAt.map { SeatCheckFreshness.isCurrent(checkedAt: $0, now: watch.now) } ?? false
                Text(line)
                    .font(.callout)
                    .foregroundStyle(current ? Color.secondary : Color.orange)
            }
        }
    }

    /// What the watcher actually holds,  always shown:  a watcher that is off,  watching
    /// nothing,  or missing a stream that failed to start is a warning,  never a hidden line
    /// (GRID-37).  The paths no started watch covers are folded under it.
    private var watchLine: some View {
        let line = GridPresentation.WatchLine.make(
            isWatching: monitor.isWatching,
            coverage: monitor.watchCoverage,
            seatCount: monitor.watchedSeats.count,
            recheckSeconds: DriftMonitor.safetyNetInterval
        )
        return VStack(alignment: .leading, spacing: 4) {
            Label(line.text, systemImage: line.tone == .watching ? "eye" : "eye.slash")
                .font(.callout)
                .foregroundStyle(line.tone == .watching ? Color.secondary : Color.orange)
                .fixedSize(horizontal: false, vertical: true)
            UnwatchedPathsDisclosure(coverage: monitor.watchCoverage)
        }
    }

    /// One count,  opening the grid on the seats it counts.  A nil count reads unknown,
    /// never zero.
    private func countCard(
        title: String,
        systemImage: String,
        count: Int?,
        tint: Color,
        lines: [String],
        filter: GridStateFilter
    ) -> some View {
        OverviewCardButton(hint: "Opens \(MusterDestination.complianceGrid.title), showing \(filter.rawValue)") {
            gridRequest = filter
            selection = .complianceGrid
        } label: {
            cardBody(title: title, systemImage: systemImage, count: count, tint: tint, lines: lines)
        }
    }

    private func cardBody(title: String, systemImage: String, count: Int?, tint: Color, lines: [String]) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Label(title, systemImage: systemImage)
                    .font(.headline)
                Spacer()
                Image(systemName: "chevron.right")
                    .foregroundStyle(.tertiary)
                    .accessibilityHidden(true)
            }
            Text(count.map { "\($0)" } ?? "\u{2014}")
                .font(.largeTitle.weight(.semibold).monospaced())
                .foregroundStyle(tint)
            if count == nil {
                Text("Not known")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                ForEach(lines, id: \.self) { line in
                    Text(line)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }
}

/// A card that is a button,  and looks like one:  a chevron,  a border that answers the
/// pointer,  and a hint that says where it goes.
private struct OverviewCardButton<CardLabel: View>: View {
    let hint: String
    let action: () -> Void
    let label: CardLabel
    @State private var hovering = false

    init(hint: String, action: @escaping () -> Void, @ViewBuilder label: () -> CardLabel) {
        self.hint = hint
        self.action = action
        self.label = label()
    }

    var body: some View {
        Button(action: action) {
            label
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(14)
                .background(.background, in: RoundedRectangle(cornerRadius: 12))
                .overlay {
                    RoundedRectangle(cornerRadius: 12)
                        .strokeBorder(hovering ? Color.accentColor : Color.secondary.opacity(0.3), lineWidth: 1)
                }
                .contentShape(RoundedRectangle(cornerRadius: 12))
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .accessibilityHint(hint)
    }
}
