import SwiftUI

/// The three panels that were Operations:  the Mac's background agents,  the server's
/// updates,  and the history of actions run from the Mac.
///
/// Operations held all three on one page under the Server heading,  so the Mac's agents
/// could be stopped from under a heading that said Server.  Each part is now its own panel
/// under the place it acts on,  and they share one read:  the saved Mac report,  the
/// allowlist and the audit log.  Reading the Mac's agents collects current agents through
/// the existing read-only collector without writing a report.  Changes use `OpsController`:
/// plan,  review,  Touch ID,  re-plan,  then run.
struct OperationsView: View {
    /// Which of the three panels this is.
    enum Part {
        case agents
        case updates
        case history

        /// The panel's place in the sidebar,  which names it.
        var destination: MusterDestination {
            switch self {
            case .agents: return .macAgents
            case .updates: return .serverUpdates
            case .history: return .actionHistory
            }
        }
    }

    let part: Part

    /// What the menu knows about reaching the server,  so an update is not offered as if it
    /// could run when the Mac already knows the server cannot be reached.
    @EnvironmentObject private var watch: PlaceWatch
    /// The agents shown:  the newest good reading of the saved file or of a live collection.
    @State private var agents = MacAgentsShown()
    /// When the saved file was last read,  and when the Mac last woke.
    @State private var readAt: Date?
    @State private var wokeAt: Date?
    @State private var allowlist: OpsAllowlist?
    @State private var allowlistPath = ""
    @State private var audit: OpsAuditReading?
    @State private var auditSearch = ""
    @State private var auditHostFilter: OpsAuditHostFilter = .all
    @State private var auditResultFilter: OpsAuditResultFilter = .all
    @State private var auditExpanded = false
    @State private var loading = false
    @State private var collectingAgents = false
    @State private var refreshRequests = OperationsRefreshRequests()
    @ObservedObject private var controller = OpsController.shared

    init(part: Part) {
        self.part = part
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                header
                switch part {
                case .agents:
                    HogHunterMacPanel()
                    if loading && agents.reading == nil {
                        Text("Reading the Mac's agents\u{2026}")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                    } else {
                        TimelineView(.periodic(from: .now, by: ReportFreshness.tickInterval)) { context in
                            agentsSection(agents, now: context.date)
                        }
                    }
                case .updates:
                    if loading && allowlist == nil {
                        Text("Reading the allowlist\u{2026}")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                    } else {
                        updatesSection
                    }
                case .history:
                    if loading && audit == nil {
                        Text("Reading the action log\u{2026}")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                    } else {
                        auditSection
                    }
                }
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 18)
        }
        // The saved file,  the allowlist and the log are read again every minute and when the
        // Mac wakes,  so a newer file never sits unread beside older rows.
        .rereadsOnTickAndWake(onWake: { wokeAt = Date() }) {
            await load(collectAgents: false)
        }
        .onChange(of: controller.completedRuns) { _, _ in
            let localAgentChanged: Bool
            if part == .agents, let action = controller.phase.action, case .macAgent = action {
                localAgentChanged = true
            } else {
                localAgentChanged = false
            }
            Task { await load(collectAgents: localAgentChanged) }
        }
    }

    // MARK: The header

    private var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(part.destination.title)
                    .font(.largeTitle.weight(.semibold))
                Spacer()
                Button {
                    Task { await load(collectAgents: part == .agents) }
                } label: {
                    Label(refreshTitle, systemImage: "arrow.clockwise")
                }
                .disabled(loading || collectingAgents || controller.isBusy)
                .help(refreshHelp)
            }
            Text(description)
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if loading || collectingAgents {
                HStack(spacing: 6) {
                    ProgressView().controlSize(.small)
                    Text(collectingAgents ? "Reading the Mac's agents\u{2026}" : "Reading\u{2026}")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            if controller.isBusy {
                HStack(spacing: 6) {
                    ProgressView().controlSize(.small)
                    Text(controller.phase.action?.title ?? "An action is running.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    /// The panel's one reread,  named for what it reads.
    private var refreshTitle: String {
        switch part {
        case .agents: return "Read The Mac's Agents"
        case .updates: return "Read The Allowlist Again"
        case .history: return "Read The Log Again"
        }
    }

    private var refreshHelp: String {
        switch part {
        case .agents: return "Checks the Mac's current agents without changing them."
        case .updates: return "Reads the allowlist in the Mac's checkout again."
        case .history: return "Reads the Mac's action log again."
        }
    }

    private var description: String {
        let gap = ServerStatusCopy.sentenceGap
        switch part {
        case .agents:
            return "The LaunchAgents the Mac runs for the fleet, and Hog Hunter's report about the Mac.\(gap)A change shows its plan and asks Touch ID before it runs on the Mac."
        case .updates:
            return "The updates the allowlist names.\(gap)An update shows its plan and asks Touch ID before it runs on the server."
        case .history:
            return "What was run from the Mac, newest first, and the machine each action ran on."
        }
    }

    private func problemBox(_ text: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(.orange)
                .accessibilityHidden(true)
            Text(text)
                .font(.system(size: 11, design: .monospaced))
                .foregroundStyle(.orange)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(Color.orange.opacity(0.10))
    }

    private func sectionHeader(_ title: String, state: CellState?, detail: String) -> some View {
        HStack(spacing: 10) {
            Text(title)
                .font(.headline)
            if let state {
                FleetToolsStateBadge(state: state, width: 92)
            }
            Spacer()
            Text(detail)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    // MARK: The Mac's agents

    /// The agents at a moment.  Their age and verdict are worked out again for `now`,  so the
    /// rows go stale on screen when their reading does.
    @ViewBuilder
    private func agentsSection(_ shown: MacAgentsShown, now: Date) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            if let raw = shown.reading {
                // A live collection is read when it lands,  so only the saved file's read can
                // be from before a sleep.
                let freshness = raw.freshness(now: now,
                                              readAt: shown.source == .savedFile ? readAt : nil,
                                              wokeAt: shown.source == .savedFile ? wokeAt : nil)
                let services = raw.aged(by: freshness)
                let current = services.problem == nil && services.isCurrent
                let origin: ReportOrigin = shown.source == .collectedLive
                    ? .collectedNow : .macCollector("the Mac services collector")
                sectionHeader(
                    "LaunchAgents",
                    state: current ? services.state : nil,
                    detail: services.problem == nil
                        ? "\(services.loadedCount) of \(services.agents.count) expected loaded"
                            + (services.unreadCount > 0 ? ", \(services.unreadCount) unread" : "")
                        : ""
                )
                if let line = ReportFreshnessCopy.ageLine(origin, freshness) {
                    Text(line)
                        .font(.caption)
                        .foregroundStyle(services.isCurrent ? Color.secondary : Color.orange)
                }
                if shown.source == .savedFile {
                    Text(services.path)
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                if let failed = shown.collectProblem {
                    problemBox("The last collection failed, so the rows below are from before it.\u{00A0} \(failed)")
                }
                if let problem = services.problem {
                    problemBox(problem)
                } else if freshness.verdict == .checking {
                    Text("Reading the saved file again, because the Mac woke since it was read\u{2026}")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else if !services.isCurrent {
                    problemBox("These rows are past their \(FreshnessWords.window(TimeInterval(MacServicesContract.maxAgeSeconds))) window, so they are old evidence, not current health.\u{00A0} Choose \(refreshTitle) to collect current state.")
                    // The last rows stay in view,  dimmed and without actions,  so the owner
                    // can see what they said without taking them for current health.
                    if !services.agents.isEmpty {
                        VStack(alignment: .leading, spacing: 2) {
                            GridRowHeader(labels: ["Agent", "Installed", "Last Known State", "Actions"])
                            ForEach(services.agents) { agent in
                                agentRow(agent)
                            }
                        }
                        .opacity(0.55)
                        .disabled(true)
                    }
                } else if services.agents.isEmpty {
                    Text("The file names no agents.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else {
                    GridRowHeader(labels: ["Agent", "Installed", "State", "Actions"])
                    ForEach(services.agents) { agent in
                        agentRow(agent)
                    }
                }
            } else {
                sectionHeader("LaunchAgents", state: nil, detail: "")
                Text("No file yet.\u{00A0} Choose \(refreshTitle) to collect it.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            }
        }
    }

    private func agentRow(_ agent: MacAgent) -> some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 1) {
                Text(agent.label)
                    .font(.system(size: 11, weight: .semibold, design: .monospaced))
                    .lineLimit(1)
                    .truncationMode(.middle)
                Text(agent.plistInRepo ? "plist in the repository" : "named by the allowlist")
                    .font(.system(size: 9))
                    .foregroundStyle(.secondary)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Text(agent.installed ? "yes" : "no")
                .font(.system(size: 11, design: .monospaced))
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
            HStack(spacing: 6) {
                FleetToolsStateBadge(state: agent.state, width: 76)
                Text(agent.statusText)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            HStack(spacing: 4) {
                if agent.controllable {
                    ForEach(verbs(for: agent), id: \.self) { verb in
                        let action = OpsAction.macAgent(verb: verb, label: agent.label)
                        let spoken = action.title
                        Button(verb.title) {
                            controller.plan(action)
                        }
                        .controlSize(.small)
                        .disabled(controller.refusesNewPlan)
                        .help(spoken)
                        .accessibilityLabel(spoken)
                    }
                } else {
                    Text("not in the allowlist")
                        .font(.system(size: 9))
                        .foregroundStyle(.secondary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.vertical, 2)
    }

    /// The verbs an agent gets:  the ones the allowlist names for it,  or all three when
    /// this checkout has no entry.  The helper checks the allowlist again either way.
    private func verbs(for agent: MacAgent) -> [OpsVerb] {
        let named = allowlist?.verbs(forMacAgent: agent.label) ?? []
        return named.isEmpty ? OpsVerb.allCases : named
    }

    // MARK: The server's updates

    /// Whether an update can run,  from the same reach the menu and Server Status read.
    private var serverGate: ServerActionGate {
        ServerActionGate.make(reach: ServerReach.make(status: watch.status, tools: watch.tools),
                              asked: watch.asked)
    }

    private var updatesSection: some View {
        let gate = serverGate
        return VStack(alignment: .leading, spacing: 8) {
            sectionHeader(
                "Updates",
                state: nil,
                detail: allowlist.map { "\($0.updates.count) \($0.updates.count == 1 ? "updater" : "updaters")" } ?? ""
            )
            if let allowlist, !allowlist.updates.isEmpty {
                Text("These rows are the server\u{2019}s updaters, not updates waiting to run: a row stays after its update runs. The line under a row says when it last ran and how it ended.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let note = gate.note {
                HStack(alignment: .top, spacing: 10) {
                    Text(note)
                        .font(.callout)
                        .foregroundStyle(gate.blocked ? Color.orange : Color.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    if gate.blocked {
                        if watch.isAsking {
                            ProgressView().controlSize(.small)
                        } else {
                            Button("Check The Server Now") { watch.askServer() }
                                .help("Tries the read-only route to the server.\u{00A0} It changes nothing.")
                        }
                    }
                }
            }
            if let allowlist {
                if allowlist.updates.isEmpty {
                    Text("The allowlist names no updates.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(allowlist.updates) { update in
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 10) {
                                Text(update.name)
                                    .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                Text("\(update.unit) (\(update.scope))")
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                                    .truncationMode(.middle)
                                Spacer(minLength: 0)
                                let action = OpsAction.serverUpdate(name: update.name)
                                let spoken = action.title
                                Button("Run Update") {
                                    controller.plan(action)
                                }
                                .controlSize(.small)
                                .disabled(controller.refusesNewPlan || gate.blocked)
                                .help(gate.blocked ? (gate.note ?? spoken) : spoken)
                                .accessibilityLabel(spoken)
                            }
                            if let run = updateRunState(update) {
                                Text(run.text)
                                    .font(.system(size: 10, weight: .medium))
                                    .foregroundStyle(run.failed ? Color.red : Color.accentColor)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            if let status = updateStatus(update) {
                                Text(status.text)
                                    .font(.system(size: 10))
                                    .foregroundStyle(status.failed ? Color.red : Color.secondary)
                                    .lineLimit(1)
                                    .help(status.text)
                            }
                        }
                        .padding(.vertical, 2)
                    }
                }
            } else {
                problemBox("The allowlist could not be read at \(allowlistPath), so no update is offered.")
            }
        }
    }

    /// The live word for this update while this Mac plans or runs it,  and right after:
    /// the sheet's own stage sentence during the run,  then the result's title and advice.
    /// Nil when the controller's one plan is for something else or nothing is in flight.
    private func updateRunState(_ update: OpsAllowlist.Update) -> (text: String, failed: Bool)? {
        let action = OpsAction.serverUpdate(name: update.name)
        switch controller.phase {
        case .planning(let shown) where shown == action:
            return ("Reading its plan\u{2026}", false)
        case .review(let shown, _) where shown == action:
            return ("Its plan is open for review.", false)
        case .running(let shown, _) where shown == action:
            if let stage = controller.runStage {
                let elapsed = controller.stageStartedAt.map { Date().timeIntervalSince($0) } ?? 0
                return (stage.sentence(for: action, elapsed: elapsed), false)
            }
            return ("Running\u{2026}", false)
        case .finished(let shown, let outcome) where shown == action:
            let advice = outcome.advice(for: action).map { ServerStatusCopy.sentenceGap + $0 } ?? ""
            return (outcome.resultTitle(for: action) + advice,
                    outcome.kind == .failed || outcome.kind == .refused)
        case .failed(let shown, let problem) where shown == action:
            return (problem, true)
        default:
            return nil
        }
    }

    /// The read-only status under an update's row:  the last run of its unit,  from the
    /// status report's own timer row,  and how far the component trails its upstream
    /// when the collector counted it.  Nil when the report says nothing about either.
    private func updateStatus(_ update: OpsAllowlist.Update) -> (text: String, failed: Bool)? {
        var parts: [String] = []
        var failed = false
        if let services = watch.status?.services,
           let service = services.first(where: { $0.job == update.unit })
                ?? services.first(where: { $0.unit == update.unit }),
           let run = service.runText() {
            parts.append(run)
            failed = service.lastRunFailed
        }
        if let row = watch.status?.updates.first(where: { $0.name == update.name }),
           let behind = row.commitsBehind {
            let upstream = row.upstream ?? "upstream"
            parts.append(behind == 0 ? "Up to date with \(upstream)." : "\(behind) behind \(upstream).")
        }
        guard !parts.isEmpty else { return nil }
        return (parts.joined(separator: ServerStatusCopy.sentenceGap), failed)
    }

    // MARK: The action history

    private var auditSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionHeader(
                "Actions",
                state: nil,
                detail: auditExpanded
                    ? "all parsed rows in recent 256 KB tail, newest first"
                    : "last \(OpsAuditLog.defaultLimit) rows of recent 256 KB tail, newest first"
            )
            if let audit {
                if let problem = audit.problem {
                    problemBox(problem)
                } else if audit.entries.isEmpty {
                    Text("Nothing has been run from the Mac yet.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                } else {
                    auditToolbar(audit: audit)
                    let visible = audit.filteredEntries(
                        host: auditHostFilter,
                        result: auditResultFilter,
                        search: auditSearch
                    )
                    if visible.isEmpty {
                        HStack(spacing: 8) {
                            Text("No actions match the current filter.")
                                .font(.callout)
                                .foregroundStyle(.secondary)
                            Button("Reset Filters") {
                                auditSearch = ""
                                auditHostFilter = .all
                                auditResultFilter = .all
                            }
                            .buttonStyle(.link)
                        }
                    } else {
                        GridRowHeader(labels: ["Time", "Machine", "Verb", "Target", "Result"])
                        LazyVStack(alignment: .leading, spacing: 0) {
                            ForEach(visible) { entry in
                                auditRow(entry)
                            }
                        }
                    }
                    if !auditExpanded && audit.moreCount > 0 {
                        Button("Show All \(audit.totalParsed) Recent Tail Rows (\(audit.moreCount) More)") {
                            auditExpanded = true
                            Task { await load(collectAgents: false) }
                        }
                        .font(.caption.weight(.medium))
                        .buttonStyle(.link)
                    } else if auditExpanded && audit.totalParsed > OpsAuditLog.defaultLimit {
                        Button("Show First \(OpsAuditLog.defaultLimit) Rows") {
                            auditExpanded = false
                            Task { await load(collectAgents: false) }
                        }
                        .font(.caption.weight(.medium))
                        .buttonStyle(.link)
                    }
                }
                if audit.unreadable > 0 {
                    Text("\(audit.unreadable) line(s) of the log could not be read.")
                        .font(.caption)
                        .foregroundStyle(.orange)
                }
                Text(audit.path)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
        }
    }

    private func auditToolbar(audit: OpsAuditReading) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                MusterSearchField(prompt: "Filter verb, target, machine, or result\u{2026}", text: $auditSearch)
                Picker("Machine", selection: $auditHostFilter) {
                    ForEach(OpsAuditHostFilter.allCases) { option in
                        Text(option.label).tag(option)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .fixedSize()
                Picker("Result", selection: $auditResultFilter) {
                    ForEach(OpsAuditResultFilter.allCases) { option in
                        Text(option.label).tag(option)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .fixedSize()
            }
            Text("Loaded \(audit.entries.count) of \(audit.totalParsed) rows from recent 256 KB tail")
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    private func auditRow(_ entry: OpsAuditEntry) -> some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 0) {
                GridCellText(value: entry.clockText)
                if let date = entry.date {
                    Text(FleetTime.ageText(since: date) + " ago")
                        .font(.system(size: 9, design: .monospaced))
                        .foregroundStyle(.secondary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            GridCellText(value: ActionHistoryWords.host(entry.host, via: entry.via))
                .frame(maxWidth: .infinity, alignment: .leading)
            GridCellText(value: entry.verb ?? "\u{2014}")
                .frame(maxWidth: .infinity, alignment: .leading)
            GridCellText(value: entry.target ?? "\u{2014}", emphasised: true)
                .lineLimit(1)
                .truncationMode(.middle)
                .frame(maxWidth: .infinity, alignment: .leading)
            Text(entry.result ?? "unknown")
                .font(.system(size: 11, weight: .medium, design: .monospaced))
                .foregroundStyle(entry.state.tint)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.vertical, 1)
        .contextMenu {
            Button("Copy Row Summary") {
                MusterClipboard.copy(
                    "\(entry.clockText) [\(entry.host ?? "-")] \(entry.verb ?? "-") \(entry.target ?? "-") -> \(entry.result ?? "unknown")"
                )
            }
            if let target = entry.target, !target.isEmpty {
                Button("Copy Target") {
                    MusterClipboard.copy(target)
                }
            }
        }
    }

    // MARK: The read

    /// Read local operations data and, when requested, obtain a fresh agent snapshot.
    private func load(collectAgents: Bool = true) async {
        refreshRequests.request(collectAgents: collectAgents)
        await drainPendingRefreshes()
    }

    private func drainPendingRefreshes() async {
        guard !loading else { return }
        if refreshRequests.metadataRequested {
            loading = true
            defer { loading = false }
            var metadataPasses = 0
            repeat {
                refreshRequests.beginMetadataRead()
                metadataPasses += 1
                let servicesURL = MacServicesReportReader.reportURL()
                let allowlistURL = OpsAllowlist.url(repoRoot: FleetConfigLocation.resolve().repoRoot)
                let auditURL = OpsAuditLog.logURL()
                // Stamped with the time the read started,  so bytes read before a sleep are never
                // stamped after the wake.  A wake mid-read queues its own pass through
                // refreshRequests,  so the loop reads again.
                let started = Date()
                let auditLimit = auditExpanded ? OpsAuditLog.expandedLimit : OpsAuditLog.defaultLimit
                let (readServices, readAllowlist, readAudit) = await Task.detached(priority: .userInitiated) {
                    (
                        MacServicesReportReader.read(at: servicesURL),
                        OpsAllowlist.read(at: allowlistURL),
                        OpsAuditLog.read(at: auditURL, limit: auditLimit)
                    )
                }.value
                // A newer saved file replaces older rows,  and a file that could not be read
                // never replaces good ones.
                // Only a read that the rows now come from counts as read after a wake:  a file
                // that was discarded leaves the rows checking.
                if agents.takeSaved(readServices) {
                    readAt = started
                }
                allowlist = readAllowlist
                allowlistPath = allowlistURL.path
                audit = readAudit
            } while refreshRequests.shouldRepeatMetadataRead(completedPasses: metadataPasses)
        }
        if refreshRequests.agentsRequested && !collectingAgents {
            collectingAgents = true
            defer { collectingAgents = false }
            repeat {
                refreshRequests.beginAgentRead()
                schedulePendingMetadataRead()
                // A failed collection keeps the last good rows and says why beside them.
                let collected = await MacServicesCollector(repoRoot: FleetConfigLocation.resolve().repoRoot).collect()
                agents.takeCollected(collected)
            } while refreshRequests.agentsRequested
        }
        schedulePendingMetadataRead()
    }

    private func schedulePendingMetadataRead() {
        guard refreshRequests.scheduleMetadataDrainIfNeeded() else { return }
        Task {
            refreshRequests.beginScheduledMetadataDrain()
            await drainPendingRefreshes()
        }
    }
}

#Preview {
    OperationsView(part: .agents)
        .environmentObject(PlaceWatch(interval: nil))
}
